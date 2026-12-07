# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Réglages propres à un client, modifiables dans l'interface.

Jusqu'en 2026.12, l'adresse de Zabbix, celle de GLPI et l'adresse HTTPS d'OSIRIS
vivaient seulement dans `backend/.env` : chez un client, changer l'une d'elles
supposait un accès root au serveur et un redémarrage. Elles se règlent désormais
dans Administration > OSIRIS > Réglages.

Règle de lecture, pour chaque réglage :
    1. la valeur saisie dans l'interface (table `reglage`), si elle existe ;
    2. sinon la ligne du `.env` (rien à migrer : une installation existante
       continue de tourner telle quelle) ;
    3. sinon la valeur par défaut.
L'écran affiche cette provenance : une ligne du `.env` qu'une saisie remplace
n'est jamais muette (cf. champs décoratifs).

La lecture se fait À CHAQUE usage (cache de quelques secondes), jamais une fois
pour toutes à l'import : c'est ce qui permet de changer un réglage sans
redémarrer l'API.
"""
import ipaddress
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional
from urllib.parse import urlparse

from sqlmodel import Session, select

import crypto
from models import Reglage, engine

_log = logging.getLogger("osiris.reglages")


# ── Validation ────────────────────────────────────────────────────────────────
# On REFUSE ce qui ne convient pas, avec la raison, plutôt que de corriger en
# silence. Seule exception : l'adresse de l'API Zabbix, complétée par
# « /api_jsonrpc.php » (erreur la plus fréquente, et la valeur enregistrée est
# réaffichée telle quelle : le complément se voit).

_HOTE = r"[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?"
# Gravée dans des scripts root et un appel msiexec : rien qui puisse en sortir.
URL_GLPI = re.compile(rf"https?://{_HOTE}(:\d+)?(/[A-Za-z0-9._~/\-]*)?")


def _une_ligne(v: str) -> str:
    if any(c in v for c in "\r\n\t"):
        raise ValueError("une seule ligne, sans tabulation")
    return v


def _url_zabbix(v: str) -> str:
    v = v.strip()
    if not v:
        return ""
    u = urlparse(v)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("adresse attendue sous la forme https://zabbix.exemple.fr")
    if not v.endswith("api_jsonrpc.php"):
        v = v.rstrip("/") + "/api_jsonrpc.php"
    return _une_ligne(v)


def _jeton(v: str) -> str:
    v = v.strip()
    if re.search(r"\s", v):
        raise ValueError("un jeton ne contient pas d'espace")
    return v


def _texte(v: str) -> str:
    return _une_ligne(v.strip())


def _booleen(v: str) -> str:
    v = (v or "").strip().lower()
    if v in ("1", "true", "yes", "oui", "on"):
        return "1"
    if v in ("", "0", "false", "no", "non", "off"):
        return ""
    raise ValueError("oui ou non attendu")


def _proxys(v: str) -> str:
    """Saisie « une correspondance par ligne » (ou séparées par des virgules,
    comme dans le .env) → forme du .env « ip=nom,ip2=nom2 »."""
    paires = []
    for n, morceau in enumerate(re.split(r"[\n,]", v or ""), 1):
        morceau = morceau.strip()
        if not morceau:
            continue
        if "=" not in morceau:
            raise ValueError(f"« {morceau} » : attendu « adresse du collecteur = nom du proxy »")
        cle, nom = (x.strip() for x in morceau.split("=", 1))
        if not cle or not nom:
            raise ValueError(f"« {morceau} » : il manque l'adresse ou le nom du proxy")
        paires.append(f"{cle}={nom}")
    return ",".join(paires)


def _url_glpi(v: str) -> str:
    v = v.strip()
    if v and not URL_GLPI.fullmatch(v):
        raise ValueError("adresse attendue sous la forme https://glpi.exemple.fr "
                         "(lettres, chiffres, points, tirets ; pas d'espace ni de guillemet)")
    return v


def _url_https(v: str) -> str:
    v = v.strip().rstrip("/")
    if not v:
        return ""
    u = urlparse(v)
    if u.scheme != "https" or not u.hostname or not re.fullmatch(_HOTE, u.hostname):
        raise ValueError("adresse attendue sous la forme https://osiris.exemple.fr")
    if u.path or u.query or u.fragment:
        raise ValueError("juste https://<nom>, sans chemin après le nom")
    try:
        ipaddress.ip_address(u.hostname)
    except ValueError:
        return v
    raise ValueError("un NOM est attendu, pas une adresse IP : le certificat ne vaut que pour un nom")


# ── Catalogue ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Definition:
    cle: str                  # nom de la variable du .env remplacée
    groupe: str               # zabbix | glpi | https
    libelle: str
    aide: str = ""
    defaut: str = ""
    secret: bool = False
    avance: bool = False
    genre: str = "texte"      # texte | booleen | lignes
    exemple: str = ""
    valider: Callable[[str], str] = field(default=_texte, compare=False)


DEFINITIONS: tuple[Definition, ...] = (
    Definition("ZABBIX_API_URL", "zabbix", "Adresse de l'API Zabbix",
               "OSIRIS y crée l'hôte de chaque machine déployée. « /api_jsonrpc.php » est ajouté s'il manque.",
               exemple="https://zabbix.exemple.fr", valider=_url_zabbix),
    Definition("ZABBIX_API_TOKEN", "zabbix", "Jeton d'API",
               "Créé dans Zabbix (Utilisateurs > Jetons d'API). Gardé chiffré, jamais réaffiché.",
               secret=True, valider=_jeton),
    Definition("ZABBIX_DEPLOYED_GROUP", "zabbix", "Groupe des machines déployées",
               "Groupe d'hôtes où OSIRIS range les machines. OSIRIS ne modifie ou ne retire que les hôtes de ce groupe.",
               exemple="OSIRIS-deployes"),
    Definition("ZABBIX_PROXY_MAP", "zabbix", "Proxys par site",
               "Une ligne par site : adresse du collecteur (celle saisie sur l'hyperviseur ou l'organisation) = nom du proxy dans Zabbix. "
               "Sans correspondance, l'hôte n'est PAS créé (il serait muet).",
               genre="lignes", exemple="192.0.2.10 = proxy-paris", valider=_proxys),
    Definition("ZABBIX_TEMPLATE_LINUX", "zabbix", "Modèle Linux", "Nom du modèle lié aux machines Linux.",
               defaut="Linux by Zabbix agent active", avance=True),
    Definition("ZABBIX_TEMPLATE_WINDOWS", "zabbix", "Modèle Windows", "Nom du modèle lié aux machines Windows.",
               defaut="Windows by Zabbix agent active", avance=True),
    Definition("ZABBIX_SUBGROUP_BY_ORG", "zabbix", "Un sous-groupe par organisation",
               "Range chaque machine dans « <groupe>/<organisation> ». Le jeton doit alors avoir le droit de créer des groupes.",
               avance=True, genre="booleen", valider=_booleen),
    Definition("GLPI_SERVER_URL", "glpi", "Adresse du serveur GLPI",
               "L'agent GLPI est posé sur chaque poste et envoie son inventaire à cette adresse. Vide = aucun agent posé.",
               exemple="https://glpi.exemple.fr", valider=_url_glpi),
    Definition("OSIRIS_URL_HTTPS", "https", "Adresse HTTPS d'OSIRIS",
               "Le nom porté par le certificat. Les machines parlent à OSIRIS en HTTPS par ce nom, épinglé sur l'adresse IP d'OSIRIS. "
               "Vide = les machines restent en HTTP. Elle est gravée dans les gabarits Linux au scellement : "
               "la changer impose de resceller les gabarits.",
               exemple="https://osiris.exemple.fr", valider=_url_https),
)

PAR_CLE = {d.cle: d for d in DEFINITIONS}

GROUPES = {
    "zabbix": "Supervision Zabbix",
    "glpi": "Inventaire GLPI",
    "https": "Adresse HTTPS",
}


# ── Lecture ───────────────────────────────────────────────────────────────────
# Toutes les lignes de la table d'un coup, gardées quelques secondes : un
# enregistrement Zabbix lit sept réglages, pas question de faire sept requêtes.
# Une écriture vide le cache de CE processus ; un autre processus voit la
# nouvelle valeur au plus tard après _TTL secondes.

_TTL = 5.0
_cache: Optional[dict] = None
_cache_le = 0.0
_alerte_le = -1e9
_verrou = threading.Lock()


def vider_cache() -> None:
    global _cache
    with _verrou:
        _cache = None


def _saisis() -> dict:
    global _cache, _cache_le, _alerte_le
    with _verrou:
        if _cache is not None and time.monotonic() - _cache_le < _TTL:
            return _cache
    try:
        with Session(engine) as s:
            lignes = {r.cle: r for r in s.exec(select(Reglage)).all()}
    except Exception as e:      # noqa: BLE001
        # Base injoignable, ou table pas encore créée (API pas encore migrée) :
        # le .env s'applique, comme avant cette table. Pas mis en cache, pour
        # relire la base dès qu'elle revient.
        if time.monotonic() - _alerte_le > 60:      # une ligne par minute, pas par lecture
            _alerte_le = time.monotonic()
            _log.warning("Réglages illisibles en base, repli sur le .env : %s", e)
        return {}
    with _verrou:
        _cache, _cache_le = lignes, time.monotonic()
    return lignes


def _lire_saisie(r: Reglage) -> str:
    d = PAR_CLE.get(r.cle)
    return crypto.decrypt(r.valeur) if d and d.secret else r.valeur


def valeur(cle: str) -> str:
    """La valeur qui s'applique : saisie dans l'interface > .env > défaut."""
    d = PAR_CLE[cle]
    r = _saisis().get(cle)
    if r is not None:
        return _lire_saisie(r)
    env = os.environ.get(cle)
    return env.strip() if env is not None else d.defaut


def provenance(cle: str) -> str:
    """« interface », « fichier » (.env), « defaut » ou « vide »."""
    if cle in _saisis():
        return "interface"
    if os.environ.get(cle, "").strip():
        return "fichier"
    return "defaut" if PAR_CLE[cle].defaut else "vide"


def decrire(groupe: str) -> dict:
    """Ce que l'écran affiche pour un groupe. Un secret n'est JAMAIS renvoyé :
    seulement s'il est renseigné."""
    lignes = _saisis()
    reglages = []
    for d in DEFINITIONS:
        if d.groupe != groupe:
            continue
        v = valeur(d.cle)
        r = lignes.get(d.cle)
        reglages.append({
            "cle": d.cle, "libelle": d.libelle, "aide": d.aide, "genre": d.genre,
            "secret": d.secret, "avance": d.avance, "exemple": d.exemple,
            "defaut": d.defaut,
            "valeur": None if d.secret else v,
            "renseigne": bool(v),
            "provenance": provenance(d.cle),
            # Une ligne du .env remplacée par une saisie : à dire, pour que
            # personne ne la modifie en croyant changer quelque chose.
            "fichier_remplace": bool(r is not None and os.environ.get(d.cle, "").strip()),
            "modifie_le": r.modifie_le.isoformat() if r is not None and r.modifie_le else None,
            "modifie_par": r.modifie_par if r is not None else "",
        })
    return {"id": groupe, "titre": GROUPES[groupe], "reglages": reglages}


# ── Écriture ──────────────────────────────────────────────────────────────────

def valider(groupe: str, valeurs: dict) -> dict:
    """Vérifie et normalise une saisie. Lève ValueError(« Libellé : raison »)
    à la première valeur refusée — rien n'est enregistré dans ce cas."""
    propres = {}
    for cle, brute in valeurs.items():
        d = PAR_CLE.get(cle)
        if d is None or d.groupe != groupe:
            raise ValueError(f"Réglage inconnu dans « {GROUPES.get(groupe, groupe)} » : {cle}")
        if not isinstance(brute, str):
            raise ValueError(f"{d.libelle} : texte attendu")
        try:
            propres[cle] = d.valider(brute)
        except ValueError as e:
            raise ValueError(f"{d.libelle} : {e}") from None
    return propres


def enregistrer(session: Session, groupe: str, valeurs: dict, retirer: list, par: str) -> list:
    """Enregistre les valeurs saisies (déjà validées par `valider`) et retire
    celles qu'on rend au .env. Sans commit : l'appelant commit avec son audit.
    Renvoie les clés modifiées (jamais les valeurs : il y a un secret)."""
    for cle in retirer:
        d = PAR_CLE.get(cle)
        if d is None or d.groupe != groupe:
            raise ValueError(f"Réglage inconnu dans « {GROUPES.get(groupe, groupe)} » : {cle}")
    maintenant = datetime.now(timezone.utc)
    touchees = []
    for cle, v in valeurs.items():
        stockee = crypto.encrypt(v) if PAR_CLE[cle].secret else v
        r = session.get(Reglage, cle)
        if r is None:
            r = Reglage(cle=cle)
        elif _lire_saisie(r) == v:
            continue
        r.valeur, r.modifie_le, r.modifie_par = stockee, maintenant, par
        session.add(r)
        touchees.append(cle)
    for cle in retirer:
        r = session.get(Reglage, cle)
        if r is not None:
            session.delete(r)
            touchees.append(cle)
    return touchees


def valeurs_a_tester(groupe: str, saisie: dict) -> dict:
    """Ce que « Tester » doit essayer : la saisie EN COURS (pas encore
    enregistrée) par-dessus les valeurs qui s'appliquent. Un secret laissé vide
    garde la valeur actuelle : on teste avant d'enregistrer sans le retaper."""
    effectives = {d.cle: valeur(d.cle) for d in DEFINITIONS if d.groupe == groupe}
    propres = valider(groupe, {k: v for k, v in saisie.items()
                               if not (PAR_CLE.get(k) and PAR_CLE[k].secret and v == "")})
    effectives.update(propres)
    return effectives


# ── Bouton « Tester » : GLPI et adresse HTTPS ─────────────────────────────────
# (celui de Zabbix est dans zabbix.py, à côté de son client)

def _verif(libelle: str, etat: str, detail: str = "") -> dict:
    return {"libelle": libelle, "etat": etat, "detail": detail}   # ok | attention | echec


def tester_glpi(valeurs: dict, delai: float = 10) -> list:
    """Le serveur GLPI répond-il, avec un certificat valable ? On ne fait qu'un
    GET : n'importe quelle réponse HTTP (même 403 ou 405, GLPI n'aime pas qu'on
    lui parle sans inventaire) prouve qu'il est là. Vu DEPUIS OSIRIS seulement."""
    import ssl
    import urllib.error
    import urllib.request
    url = valeurs.get("GLPI_SERVER_URL", "")
    if not url:
        return [_verif("Adresse renseignée", "attention",
                       "Vide : aucun agent GLPI n'est posé sur les postes.")]
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=delai) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except urllib.error.URLError as e:
        raison = e.reason
        if isinstance(raison, ssl.SSLCertVerificationError):
            return [_verif("Certificat", "echec",
                           f"Certificat refusé ({raison.verify_message}) : l'agent des postes le refusera aussi.")]
        return [_verif("GLPI joignable", "echec", f"{url} ne répond pas : {raison}")]
    except Exception as e:      # noqa: BLE001
        return [_verif("GLPI joignable", "echec", f"{url} ne répond pas : {e}")]
    if code >= 500:
        return [_verif("GLPI joignable", "echec", f"Le serveur répond par une erreur {code}.")]
    res = [_verif("GLPI joignable", "ok", f"Répond (HTTP {code}).")]
    if url.startswith("https://"):
        res.append(_verif("Certificat", "ok", "Valable."))
    else:
        res.append(_verif("Certificat", "attention", "Adresse en HTTP : l'inventaire voyage en clair."))
    res.append(_verif("Vu depuis les postes", "attention",
                      "Testé depuis OSIRIS seulement : les réseaux des postes doivent aussi pouvoir le joindre."))
    return res


def tester_https(valeurs: dict, ip: str, delai: float = 10) -> list:
    """Ce que fera une machine : se connecter à l'IP d'OSIRIS en annonçant le
    NOM (`curl --resolve`), vérifier le certificat, puis lire /health. Une
    réponse qui n'est pas celle d'OSIRIS (autre service sur le 443) est un échec."""
    import http.client
    import json
    import socket
    import ssl
    url = valeurs.get("OSIRIS_URL_HTTPS", "")
    if not url:
        return [_verif("Adresse renseignée", "attention",
                       "Vide : les machines parlent à OSIRIS en HTTP, jeton compris.")]
    u = urlparse(url)
    nom, port = u.hostname, u.port or 443
    cible = ip or nom
    ctx = ssl.create_default_context()
    try:
        brut = socket.create_connection((cible, port), timeout=delai)
    except OSError as e:
        return [_verif("OSIRIS joignable en HTTPS", "echec",
                       f"Rien n'écoute sur {cible}:{port} ({e}). Le serveur web HTTPS est-il installé ?")]
    try:
        with ctx.wrap_socket(brut, server_hostname=nom) as tls:
            cert = tls.getpeercert()
            conn = http.client.HTTPConnection(nom, port, timeout=delai)
            conn.sock = tls
            conn.request("GET", "/health", headers={"Host": nom})
            rep = conn.getresponse()
            corps = rep.read(65536)
    except ssl.SSLCertVerificationError as e:
        brut.close()
        return [_verif("OSIRIS joignable en HTTPS", "ok", f"{cible}:{port} répond."),
                _verif("Certificat", "echec", f"Refusé pour « {nom} » : {e.verify_message}.")]
    except Exception as e:      # noqa: BLE001
        brut.close()
        return [_verif("OSIRIS joignable en HTTPS", "echec", f"{cible}:{port} : {e}")]
    res = [_verif("OSIRIS joignable en HTTPS", "ok",
                  f"{nom} épinglé sur {ip}." if ip else f"{nom} résolu par le DNS.")]
    fin = cert.get("notAfter") if cert else None
    if fin:
        jours = int((ssl.cert_time_to_seconds(fin) - time.time()) // 86400)
        res.append(_verif("Certificat", "ok" if jours > 14 else "attention",
                          f"Valable pour « {nom} », expire dans {jours} jour(s)."))
    try:
        sante = json.loads(corps)
        assert rep.status == 200 and "version" in sante
    except Exception:      # noqa: BLE001
        res.append(_verif("C'est bien OSIRIS", "echec",
                          f"/health répond HTTP {rep.status} sans la version d'OSIRIS : "
                          "un autre service occupe cette adresse."))
        return res
    res.append(_verif("C'est bien OSIRIS", "ok", f"Version {sante['version']}."))
    if not ip:
        res.append(_verif("Adresse IP d'OSIRIS", "attention",
                          "Inconnue (OSIRIS_BASE_URL n'est pas une IP) : les machines devront "
                          "résoudre ce nom par leur DNS."))
    return res
