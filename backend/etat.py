# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""État d'OSIRIS : le serveur se contrôle lui-même et le dit dans l'interface.

Mêmes contrôles que `installer-manager.sh verifier`, mais lisibles sans accès
root ni SSH (décision « OSIRIS chez un client », 07/12) : un client seul doit
pouvoir dire « c'est OSIRIS qui ne va pas » sans lire un journal.

Tout est lu SANS privilège, sous le compte de service de l'API : état des
services et résultat des sauvegardes par systemd (pas en ouvrant /srv/backup,
réservé à root), espace disque, fichiers témoins. Les journaux système, eux,
restent fermés à l'API : la commande root `installer-manager.sh diagnostic` les
ajoute au diagnostic.

Chaque point : `etat` ok | attention | echec | info. « info » ne compte pas dans
le voyant (ex. GLPI non configuré : un choix, pas une panne).
"""
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

ETATS_COMPTES = ("echec", "attention")

FICHIER_CLE = Path("/etc/osiris/cle-a-l-abri")
SAUVEGARDES = Path("/srv/backup")
IPXE = Path("/srv/tftp/ipxe.efi")
WIMBOOT = Path(__file__).resolve().parent / "static" / "wimboot"
# WinPE des PC : servi par wimboot, tiré de l'ISO Windows envoyée dans Images OS.
BOOT_WIM = Path(__file__).resolve().parent / "static" / "winpe" / "sources" / "boot.wim"
# Copié par WinPE depuis le partage pour demander à OSIRIS quelle machine il est.
CURL_PARTAGE = Path(os.environ.get("WIN_SHARE_PATH", "/srv/data/windows")) / "curl.exe"
# Disques à surveiller : un seul point par système de fichiers.
DISQUES = (("Système", "/"), ("Images et pilotes", "/srv/data"),
           ("Base de données", "/var/lib/postgresql"), ("Sauvegardes", "/srv/backup"))

SAUVEGARDE_MAX_H = 36          # quotidienne : un jour raté se voit le lendemain
REPETITION_MAX_J = 8           # hebdomadaire
DISQUE_ATTENTION, DISQUE_ECHEC = 15, 5     # % libre


def point(rubrique: str, libelle: str, etat: str, detail: str = "", conseil: str = "") -> dict:
    return {"rubrique": rubrique, "libelle": libelle, "etat": etat,
            "detail": detail, "conseil": conseil}


# ── systemd, sans privilège ───────────────────────────────────────────────────

# Chemin complet : le service de l'API a un PATH réduit à son venv, où
# `systemctl` n'existe pas (constaté à la livraison du 07/12 : cinq services
# annoncés « arrêtés » alors qu'ils tournaient).
SYSTEMCTL = shutil.which("systemctl") or "/usr/bin/systemctl"


def _systemctl(*args: str) -> str:
    try:
        r = subprocess.run([SYSTEMCTL, *args], capture_output=True, text=True, timeout=5)
        return r.stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def proprietes(unite: str, *noms: str) -> dict:
    """Propriétés systemd de l'unité. `{}` si systemd n'a rien répondu : l'état
    est alors INCONNU, ce qui n'est pas la même chose qu'arrêté."""
    sortie = _systemctl("show", "--timestamp=unix", *[f"-p{n}" for n in noms], unite)
    return dict(l.split("=", 1) for l in sortie.splitlines() if "=" in l)


def _illisible(rubrique: str, libelle: str) -> dict:
    return point(rubrique, libelle, "attention", "État illisible depuis l'interface.",
                 "sudo /opt/osiris/deploy/manager/installer-manager.sh verifier")


def _horodatage(v: str) -> Optional[float]:
    """« @1796607214 » → secondes ; vide = jamais."""
    v = (v or "").strip()
    return float(v[1:]) if v.startswith("@") and v[1:].isdigit() else None


def _il_y_a(secondes: float) -> str:
    h = int(secondes // 3600)
    if h < 1:
        return f"il y a {max(1, int(secondes // 60))} min"
    if h < 48:
        return f"il y a {h} h"
    return f"il y a {h // 24} jours"


# ── Les contrôles ─────────────────────────────────────────────────────────────

SERVICES = (
    ("postgresql", "Base de données (PostgreSQL)"),
    ("redis-server", "File de tâches (Redis)"),
    ("osiris-worker", "Tâches de fond (images, pilotes, captures)"),
    ("caddy", "Serveur web (Caddy)"),
)


def services(base_ok: bool) -> list:
    res = []
    for unite, libelle in SERVICES:
        p = proprietes(f"{unite}.service", "ActiveState", "LoadState")
        if not p:
            res.append(_illisible("Services", libelle))
        elif p.get("LoadState") == "not-found":
            res.append(point("Services", libelle, "echec", "Service absent de ce serveur.",
                             "Relancer l'installation."))
        elif p.get("ActiveState") == "active":
            res.append(point("Services", libelle, "ok"))
        else:
            res.append(point("Services", libelle, "echec", f"Arrêté ({p.get('ActiveState') or 'état illisible'}).",
                             f"sudo systemctl restart {unite}   puis, s'il retombe : journalctl -u {unite} -n 50"))
    # Le DHCP n'existe qu'en mode tout-en-un : seulement s'il est installé et activé.
    d = proprietes("dnsmasq.service", "ActiveState", "UnitFileState")
    if d.get("UnitFileState") == "enabled":
        res.append(point("Services", "Adresses et démarrage réseau des PC (dnsmasq)",
                         "ok" if d.get("ActiveState") == "active" else "echec",
                         "" if d.get("ActiveState") == "active" else "Arrêté : aucun PC ne peut démarrer sur le réseau.",
                         "" if d.get("ActiveState") == "active" else "sudo systemctl restart dnsmasq ; journalctl -u dnsmasq -n 30"))
    res.insert(0, point("Services", "Connexion à la base", "ok" if base_ok else "echec",
                        "" if base_ok else "L'API n'arrive pas à lire la base.",
                        "" if base_ok else "sudo systemctl status postgresql ; vérifier DB_* dans backend/.env"))
    return res


def deploiement(winpe: str, muets: int, hyperviseurs: int = 0) -> list:
    """Les PC démarrent sur boot.wim (wimboot) ; l'ISO WinPE ne sert qu'aux VM.
    Avant, l'ISO absente s'affichait « les PC ne peuvent pas s'installer » sur un
    serveur sans hyperviseur dont les PC s'installaient très bien : une alerte
    rouge permanente, qu'on apprend vite à ignorer."""
    res = []
    if BOOT_WIM.is_file():
        res.append(point("Déploiement", "WinPE des PC", "ok", "Prêt."))
    else:
        res.append(point("Déploiement", "WinPE des PC", "echec",
                         "Aucun WinPE : les PC Windows ne peuvent pas s'installer.",
                         "Envoyer l'ISO de Windows : Administration > Images OS > Depuis mon poste. OSIRIS en tire WinPE."))
    if CURL_PARTAGE.is_file():
        res.append(point("Déploiement", "Identification des PC (curl.exe)", "ok", "Présent sur le partage."))
    else:
        res.append(point("Déploiement", "Identification des PC (curl.exe)", "echec",
                         "Absent du partage windows : chaque PC s'arrêterait sur « machine non reconnue ».",
                         "sudo /opt/osiris/deploy/manager/installer-manager.sh installer (mêmes options qu'à l'installation)"))
    if hyperviseurs:
        res.append({
            "ok": point("Déploiement", "ISO WinPE des VM", "ok", "À jour."),
            "absente": point("Déploiement", "ISO WinPE des VM", "echec",
                             "Aucune ISO WinPE : les VM Windows ne peuvent pas démarrer leur installation.",
                             "Construire l'ISO WinPE (README, section VM Windows)."),
            "perimee": point("Déploiement", "ISO WinPE des VM", "attention",
                             "L'ISO WinPE est plus ancienne que le boot.wim qu'elle doit contenir : l'ancien WinPE est déployé sur les VM.",
                             "Reconstruire l'ISO WinPE."),
        }.get(winpe, point("Déploiement", "ISO WinPE des VM", "attention", f"État inconnu : {winpe}")))
    res.append(point("Déploiement", "Démarrage réseau (ipxe.efi, wimboot)",
                     "ok" if IPXE.is_file() and WIMBOOT.is_file() else "echec",
                     "" if IPXE.is_file() and WIMBOOT.is_file() else
                     "Manquant : " + ", ".join(n for n, f in (("ipxe.efi", IPXE), ("wimboot", WIMBOOT)) if not f.is_file()),
                     "" if IPXE.is_file() and WIMBOOT.is_file() else "Relancer l'installation (étape démarrage réseau)."))
    res.append(point("Déploiement", "VM sans nouvelles", "ok" if not muets else "attention",
                     "Aucune." if not muets else
                     f"{muets} VM créée(s) n'ont jamais donné signe de vie : leur déploiement a échoué sans le dire.",
                     "" if not muets else "Ouvrir leur fiche (filtre « En attente ») et regarder leur console."))
    return res


def _resultat_unite(rubrique, libelle, unite, max_age_s, conseil, maintenant) -> dict:
    p = proprietes(f"{unite}.service", "Result", "ExecMainExitTimestamp", "LoadState")
    if not p:
        return _illisible(rubrique, libelle)
    t = _horodatage(p.get("ExecMainExitTimestamp", ""))
    if p.get("LoadState") == "not-found":
        return point(rubrique, libelle, "echec", "Non installée sur ce serveur.", "Relancer l'installation (étape Sauvegarde).")
    if t is None:
        return point(rubrique, libelle, "attention", "Jamais passée depuis le démarrage du serveur.", conseil)
    if p.get("Result") != "success":
        return point(rubrique, libelle, "echec", f"La dernière a échoué ({_il_y_a(maintenant - t)}).", conseil)
    if maintenant - t > max_age_s:
        return point(rubrique, libelle, "echec", f"Dernière réussie {_il_y_a(maintenant - t)} : trop ancienne.", conseil)
    return point(rubrique, libelle, "ok", f"Réussie {_il_y_a(maintenant - t)}.")


def sauvegarde(maintenant: Optional[float] = None) -> list:
    maintenant = maintenant or time.time()
    res = []
    minuteries = [proprietes(f"{t}.timer", "UnitFileState") for t in ("osiris-backup", "osiris-repetition")]
    if not all(minuteries):
        res.append(_illisible("Sauvegarde", "Programmation"))
    elif not all(m.get("UnitFileState") == "enabled" for m in minuteries):
        res.append(point("Sauvegarde", "Programmation", "echec",
                         "La sauvegarde quotidienne ou la répétition hebdomadaire n'est pas programmée.",
                         "Relancer l'installation (étape Sauvegarde)."))
    res.append(_resultat_unite("Sauvegarde", "Sauvegarde de la nuit", "osiris-backup",
                               SAUVEGARDE_MAX_H * 3600,
                               "sudo systemctl start osiris-backup ; journalctl -u osiris-backup -n 40", maintenant))
    res.append(_resultat_unite("Sauvegarde", "Répétition de restauration (dimanche)", "osiris-repetition",
                               REPETITION_MAX_J * 86400,
                               "journalctl -u osiris-repetition -n 60", maintenant))
    if FICHIER_CLE.is_file():
        try:
            quand = FICHIER_CLE.read_text().strip()
        except OSError:
            quand = ""
        res.append(point("Sauvegarde", "Clé de chiffrement à l'abri", "ok",
                         f"Copiée hors du serveur le {quand}." if quand else "Copiée hors du serveur."))
    else:
        res.append(point("Sauvegarde", "Clé de chiffrement à l'abri", "attention",
                         "Jamais déclarée copiée hors du serveur. Sans elle, une sauvegarde restaurée "
                         "ailleurs a ses secrets illisibles (jonction au domaine, BitLocker, LAPS).",
                         "sudo /opt/osiris/deploy/manager/installer-manager.sh cle-a-l-abri"))
    if SAUVEGARDES.exists() and not os.path.ismount(SAUVEGARDES):
        res.append(point("Sauvegarde", "Volume des sauvegardes", "attention",
                         "Les sauvegardes sont sur le disque système : une panne du disque emporte les deux.",
                         "Monter un volume dédié sur /srv/backup."))
    return res


def _taille(o: float) -> str:
    return f"{o / 1024 ** 3:.0f} Go" if o >= 1024 ** 3 else f"{o / 1024 ** 2:.0f} Mo"


def disques(usage: Callable = shutil.disk_usage) -> list:
    res, vus = [], {}
    for libelle, chemin in DISQUES:
        if not os.path.exists(chemin):
            continue
        try:
            dev = os.stat(chemin).st_dev
        except OSError:
            continue
        if dev in vus:          # même disque qu'un précédent : on complète son nom
            vus[dev]["libelle"] += f", {libelle.lower()}"
            continue
        try:
            u = usage(chemin)
        except OSError:
            continue
        libre = 100 * u.free / u.total if u.total else 0
        etat = "echec" if libre < DISQUE_ECHEC else "attention" if libre < DISQUE_ATTENTION else "ok"
        p = point("Disque", libelle, etat, f"{_taille(u.free)} libres sur {_taille(u.total)} ({libre:.0f} %).",
                  "" if etat == "ok" else "Faire de la place (anciennes images, pilotes) ou agrandir le disque.")
        p["chemin"] = chemin
        vus[dev] = p
        res.append(p)
    return res


def https(url: str, ip: str, tester: Callable) -> list:
    if not url:
        return [point("Adresse HTTPS", "Adresse HTTPS", "info",
                      "Non configurée : les machines parlent à OSIRIS en HTTP.",
                      "Administration > OSIRIS > Réglages.")]
    verifs = tester({"OSIRIS_URL_HTTPS": url}, ip, delai=3)
    mauvaise = next((v for v in verifs if v["etat"] == "echec"), None)
    cert = next((v for v in verifs if v["libelle"] == "Certificat"), None)
    if mauvaise:
        return [point("Adresse HTTPS", "Adresse HTTPS", "echec", f"{mauvaise['libelle']} : {mauvaise['detail']}",
                      "Bouton « Tester » dans Administration > OSIRIS > Réglages.")]
    if cert and cert["etat"] == "attention":
        return [point("Adresse HTTPS", "Certificat", "attention", cert["detail"], "Renouveler le certificat.")]
    return [point("Adresse HTTPS", "Certificat", "ok", cert["detail"] if cert else "")]


def integrations(zabbix_ok: bool, glpi: str) -> list:
    return [
        point("Intégrations", "Supervision Zabbix", "ok" if zabbix_ok else "info",
              "Configurée." if zabbix_ok else "Non configurée : les machines déployées ne sont pas ajoutées à Zabbix.",
              "" if zabbix_ok else "Administration > OSIRIS > Réglages."),
        point("Intégrations", "Inventaire GLPI", "ok" if glpi else "info",
              "Configuré." if glpi else "Non configuré : aucun agent GLPI posé sur les postes.",
              "" if glpi else "Administration > OSIRIS > Réglages."),
    ]


def resumer(points: list) -> dict:
    return {e: sum(1 for p in points if p["etat"] == e) for e in ETATS_COMPTES}


# ── Assemblage, gardé une minute ──────────────────────────────────────────────
# La page et le voyant de l'en-tête (que chaque onglet ouvert interroge) lancent
# une douzaine de `systemctl` et une connexion HTTPS : pas à chaque requête.

_TTL = 60
_cache: Optional[tuple] = None
_verrou = threading.Lock()


def etat(collecter: Callable[[], list], version: str, forcer: bool = False) -> dict:
    global _cache
    with _verrou:
        if not forcer and _cache and time.monotonic() - _cache[0] < _TTL:
            return _cache[1]
    points = collecter()
    resultat = {"version": version,
                "genere_le": datetime.now(timezone.utc).isoformat(),
                "resume": resumer(points), "points": points}
    with _verrou:
        _cache = (time.monotonic(), resultat)
    return resultat


def vider_cache() -> None:
    global _cache
    with _verrou:
        _cache = None
