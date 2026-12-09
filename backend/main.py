# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
import asyncio
import anyio
import base64
import urllib.parse
import uuid as uuid_lib
import hashlib
import io
import zipfile
import ipaddress
import json
import logging
import os
import re
from pathlib import Path
import ssl
import secrets
import shutil
import string
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), ".env"))
from types import SimpleNamespace
from typing import Optional
from urllib.parse import quote
from xml.sax.saxutils import escape
from passlib.hash import sha512_crypt
from fastapi import HTTPException, FastAPI, Request, Response, Depends, Header, WebSocket, WebSocketDisconnect, BackgroundTasks, Query, UploadFile, Form
from fastapi.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
import jetons
import licences
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from pydantic import BaseModel, ConfigDict, PrivateAttr
from sqlmodel import SQLModel, Session, select, func

from arq import create_pool
from arq.connections import RedisSettings
from jinja2 import Environment, FileSystemLoader

import pyotp
import qrcode
from comptes import COMPTE_GABARIT, CompteVm, valider_cles_ssh, valider_compte
from disques import (DisqueVm, config_proxmox, disques_de, valider_disques,
                     schema_partition, valider_systeme, ROOT_GB_DEFAUT, SWAP_GB_DEFAUT,
                     VG_NOM)
from models import ApiKey, Application, AuditLog, CaptureJob, DeployLogLine, DeploymentEvent, DriverPack, DomainConfig, GabaritOsiris, Hypervisor, Machine, Organization, OsImage, Profile, Site, User, VpnTunnel, engine, init_db, normalize_model
import sites
import vpn
import vsphere
import zabbix
import reglages
import etat as etat_osiris
from auth import (
    hash_password, verify_password, create_token, valider_force_mot_de_passe,
    get_current_user, get_current_user_optional, require_admin
)
from crypto import encrypt, decrypt


# ── Démarrage ──────────────────────────────────────────────────────────────────

arq_pool = None

# Routes que les machines en cours de deploiement appellent en HTTP CLAIR : elles
# n'ont ni navigateur, ni magasin de certificats, et leur client (iPXE, curl de
# WinPE, amorcage Linux) ne suit pas les redirections. Elles doivent donc etre
# proxifiees telles quelles par le frontal.
_ROUTES_MACHINES = (
    "/boot",
    "/bootstrap/linux",
    "/bootstrap/windows",
    "/firstboot-linux/000000000000",
    "/firstboot-windows/000000000000",
    "/winpe-script/000000000000",
    "/preseed/000000000000",
    "/preseed/gabarit/debian",
)


async def _verifier_routes_machines() -> None:
    """Alerte si le frontal ne sert pas en clair les routes du deploiement.

    Le 2026-08-05, `/firstboot-linux/*` manquait au matcher du Caddyfile *installe*
    — le depot avait ete mis a jour 15 jours plus tot, pas la machine. Caddy
    repondait 308 vers HTTPS, l'amorcage des VM Linux echouait en boucle, et rien
    nulle part ne signalait la derive.

    On ne teste PAS le code exact (404 sur une MAC bidon est normal et prouve que la
    route arrive bien jusqu'a l'application) : seule une **redirection** trahit une
    route absente du frontal.
    """
    await asyncio.sleep(10)   # laisser le frontal et l'application se poser
    suspectes = []
    try:
        import aiohttp
        timeout = aiohttp.ClientTimeout(total=5)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for route in _ROUTES_MACHINES:
                try:
                    async with session.get(f"{OSIRIS_BASE_URL}{route}",
                                           allow_redirects=False) as rep:
                        if 300 <= rep.status < 400:
                            suspectes.append(f"{route} -> HTTP {rep.status}")
                except Exception as exc:
                    suspectes.append(f"{route} -> injoignable ({type(exc).__name__})")
    except Exception:
        return   # une verification de confort ne doit jamais gener le demarrage

    if suspectes:
        logging.getLogger("osiris.routes").warning(
            "Routes de deploiement NON servies en clair par le frontal : %s. "
            "Les machines ne suivent pas les redirections : PXE, WinPE et l'amorcage "
            "Linux echoueront. Verifier le matcher du Caddyfile installe "
            "(/etc/caddy/Caddyfile) face a celui du depot.",
            " ; ".join(suspectes),
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    global arq_pool
    init_db()
    _capture_recharger()
    _seed_admin()
    _seed_default_profiles()
    _seed_apps()
    # Amorce le cache : sans lui, le premier déploiement après un redémarrage
    # ne saurait pas juger la version de son agent Zabbix.
    zabbix.version_majeure_serveur()
    redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379")
    arq_pool = await create_pool(RedisSettings.from_dsn(redis_url))
    verif = asyncio.create_task(_verifier_routes_machines())
    tunnels = asyncio.create_task(_surveiller_tunnels_vpn())
    winpe = asyncio.create_task(_surveiller_winpe())
    yield
    verif.cancel()
    tunnels.cancel()
    winpe.cancel()
    await arq_pool.aclose()

limiter = Limiter(key_func=get_remote_address)
app = FastAPI(
    lifespan=lifespan,
    title="OSIRIS API",
    description=(
        "API REST du serveur de déploiement PXE OSIRIS.\n\n"
        "Authentification : `Authorization: Bearer <jwt>` ou `Authorization: Bearer osiris_sk_...` (clé API personnelle).\n\n"
        "Documentation complète : voir le README du projet."
    ),
    version="1.0.0",
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


# ── Config ─────────────────────────────────────────────────────────────────────

OSIRIS_BASE_URL = os.environ.get("OSIRIS_BASE_URL", "http://10.0.0.1:8000")


def _url_https() -> str:
    """Adresse HTTPS d'OSIRIS pour les machines, par son NOM (le certificat ne vaut
    que pour lui), ex. https://osiris.example.com. Vide = les machines restent en
    HTTP. Réglage de l'interface, sinon .env (cf. reglages.py)."""
    return reglages.valeur("OSIRIS_URL_HTTPS").rstrip("/")


def _osiris_ip() -> str:
    """L'adresse IP d'OSIRIS, lue dans OSIRIS_BASE_URL : c'est sur elle qu'on épingle
    le nom HTTPS (`curl --resolve`), les VLAN clients ne le résolvant pas."""
    ip = re.compile(r"\d{1,3}(\.\d{1,3}){3}")
    hote = urllib.parse.urlparse(OSIRIS_BASE_URL).hostname or ""
    if ip.fullmatch(hote):
        return hote
    repli = os.environ.get("OSIRIS_IP", "")
    return repli if ip.fullmatch(repli) else ""
OSIRIS_IP       = os.environ.get("OSIRIS_IP", "10.0.0.1")
SSH_PUBKEY      = os.environ.get("OSIRIS_SSH_PUBKEY", "").strip()
ADMIN_EMAIL     = os.environ.get("ADMIN_EMAIL", "admin@osiris.local")
ADMIN_PASSWORD  = os.environ.get("ADMIN_PASSWORD", "changeme")
WIN_SHARE_PATH  = os.environ.get("WIN_SHARE_PATH", "/srv/data/windows")
# Seul dépôt où WinPE écrit : le partage `windows` est en lecture seule pour les
# invités, sinon n'importe qui sur le réseau remplaçait ce que les PC exécutent.
CAPTURE_SHARE_PATH = os.environ.get("CAPTURE_SHARE_PATH", "/srv/data/captures")


def _mot_de_passe_installation() -> str:
    """Mot de passe aléatoire du compte d'installation `osiris-admin`.

    Il y avait UNE valeur pour toutes les machines, avec un défaut écrit dans ce
    fichier — donc publié avec le dépôt — et servie sans authentification. Elle
    était censée ne vivre que quelques minutes, jusqu'à ce que LAPS prenne le
    relais ; mais quand LAPS échoue, `osiris-admin` est gardé exprès pour ne pas
    enfermer dehors, et il restait avec ce mot de passe connu de tous. Un gabarit
    scellé, lui, le porte pendant des mois.

    Complexité Windows : au moins trois classes de caractères, sinon l'OOBE
    refuse le compte. On en garantit quatre.
    """
    alphabet = string.ascii_letters + string.digits
    corps = "".join(secrets.choice(alphabet) for _ in range(20))
    return corps + secrets.choice(string.ascii_uppercase) + secrets.choice(string.ascii_lowercase) \
        + secrets.choice(string.digits) + secrets.choice("!#%+-=")


def _mot_de_passe_installation_machine(session: Session, machine: Machine) -> str:
    """Celui d'UNE machine, conservé chiffré à la place du mot de passe LAPS.

    Le même pour toute l'installation (WinPE peut relire le fichier de réponses)
    et lisible par un admin dans OSIRIS : si LAPS échoue, c'est le seul mot de
    passe administrateur local de la machine. LAPS le remplace ensuite.
    """
    if machine.laps_password:
        return decrypt(machine.laps_password)
    mdp = _mot_de_passe_installation()
    machine.laps_password = encrypt(mdp)
    session.add(machine)
    session.commit()
    session.refresh(machine)   # l'appelant relit la fiche une fois la session fermée
    return mdp

# Mapping IANA → noms Windows (subset courant MSP France)
_LINUX_TO_WIN_TZ: dict[str, str] = {
    "Europe/Paris":      "Romance Standard Time",
    "Europe/Brussels":   "Romance Standard Time",
    "Europe/Luxembourg": "Romance Standard Time",
    "Europe/London":     "GMT Standard Time",
    "Europe/Berlin":     "W. Europe Standard Time",
    "Europe/Madrid":     "Romance Standard Time",
    "Europe/Rome":       "W. Europe Standard Time",
    "Europe/Amsterdam":  "W. Europe Standard Time",
    "Europe/Zurich":     "W. Europe Standard Time",
    "America/New_York":  "Eastern Standard Time",
    "America/Chicago":   "Central Standard Time",
    "America/Denver":    "Mountain Standard Time",
    "America/Los_Angeles": "Pacific Standard Time",
    "UTC": "UTC",
}

def _win_timezone(tz: str) -> str:
    return _LINUX_TO_WIN_TZ.get(tz, tz)  # retourne la valeur telle quelle si déjà au format Windows

allowed_origins = os.environ.get("ALLOWED_ORIGINS", "").split(",")

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Pilotes réseau WinPE : servis à wimboot au démarrage PXE (voir _winpe_chain_lines).
# Monté AVANT /static, sinon le mount le plus générique capterait le chemin.
WINPE_DRIVERS_PATH = os.environ.get("WINPE_DRIVERS_PATH", "/srv/data/windows/winpe-drivers")
if os.path.isdir(WINPE_DRIVERS_PATH):
    app.mount("/static/winpe-drivers",
              StaticFiles(directory=WINPE_DRIVERS_PATH), name="winpe-drivers")

app.mount("/static", StaticFiles(directory="static"), name="static")

class ConnectionManager:
    """Garde la liste des connexions WebSocket ouvertes et diffuse les messages."""
    def __init__(self):
        self.active: list[WebSocket] = []

    async def connect(self, ws: WebSocket) -> bool:
        """N'abonne la connexion qu'une fois son jeton vérifié.

        Le flux diffuse les MAC et les journaux de déploiement : il était ouvert à
        quiconque atteignait OSIRIS, et une MAC suffit à réclamer les scripts d'une
        machine en cours d'installation. Un navigateur ne sait pas poser d'en-tête
        sur un WebSocket, et un jeton dans l'URL finirait dans les journaux
        d'accès : il arrive donc en PREMIER MESSAGE, dans les cinq secondes.
        """
        await ws.accept()
        try:
            jeton = (await asyncio.wait_for(ws.receive_text(), timeout=5)).strip()
            get_current_user(jeton)
        except Exception:
            await ws.close(code=4401)
            return False
        self.active.append(ws)
        return True

    def disconnect(self, ws: WebSocket):
        if ws in self.active:
            self.active.remove(ws)

    async def broadcast(self, data: dict):
        message = json.dumps(data)
        for ws in self.active.copy():
            try:
                await ws.send_text(message)
            except Exception:
                self.disconnect(ws)

manager = ConnectionManager()

_deploy_progress: dict[str, int] = {}

# Au-dela de cette limite, on cesse de persister les lignes d'un MEME deploiement.
# Une machine coincee dans une boucle PXE peut poster sans fin ; passe quelques
# milliers de lignes le journal n'a de toute facon plus aucune valeur de diagnostic,
# et rien ne doit pouvoir faire grossir la base indefiniment.
DEPLOY_LOG_MAX_LINES = 5000

# ── Mode capture : mac → {wim_name, registered_at, status} ───────────────────
# Copie de travail de la table capture_job : toute écriture passe par _capture_sauver.
_capture_jobs: dict[str, dict] = {}


def _capture_sauver(mac: str) -> None:
    """Reporte en base l'état de la capture de cette MAC (absente = supprimée)."""
    job = _capture_jobs.get(mac)
    with Session(engine) as session:
        ligne = session.get(CaptureJob, mac)
        if job is None:
            if ligne:
                session.delete(ligne)
        else:
            ligne = ligne or CaptureJob(mac=mac, wim_name="", status="", registered_at="")
            for champ in ("wim_name", "status", "registered_at"):
                setattr(ligne, champ, job[champ])
            for champ in ("finished_at", "error", "statut_avant"):
                setattr(ligne, champ, job.get(champ, ""))
            session.add(ligne)
        session.commit()


def _capture_recharger() -> None:
    """Au démarrage : sans cela, une VM encore sur WinPE serait déployée, donc effacée."""
    with Session(engine) as session:
        for ligne in session.exec(select(CaptureJob)).all():
            job = {"mac": ligne.mac, "wim_name": ligne.wim_name, "status": ligne.status,
                   "registered_at": ligne.registered_at, "statut_avant": ligne.statut_avant}
            if ligne.finished_at:
                job["finished_at"] = ligne.finished_at
            if ligne.error:
                job["error"] = ligne.error
            _capture_jobs[ligne.mac] = job


def _capture_rendre_statut(mac: str) -> None:
    """Fin de capture : la machine retrouve son statut d'avant. Restée « en attente »,
    elle serait déployée, donc effacée, au prochain démarrage sur WinPE ou en PXE."""
    job = _capture_jobs.get(mac) or {}
    avant = job.get("statut_avant")
    if not avant:
        return
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == mac)).first()
        if machine and machine.status in ("pending", "deploying"):
            machine.status = avant
            session.add(machine)
            session.commit()


jinja_env = Environment(
    loader=FileSystemLoader("templates"),
    trim_blocks=True,    # supprime le saut de ligne après un bloc {% %}
    lstrip_blocks=True,  # supprime les espaces avant un bloc {% %} en début de ligne
    autoescape=False,    # on gère l'échappement XML manuellement
)

def _bash_squote(s: str) -> str:
    """Entoure une valeur de guillemets simples bash, en echappant les apostrophes internes.
    Sur pour tout caractere : dollar, guillemets, backtick, backslash, espaces, etc."""
    return "'" + str(s).replace("'", "'\\''") + "'"

jinja_env.filters["bash_squote"] = _bash_squote


def _cmd_texte(s: str) -> str:
    """Texte libre inséré dans un script batch (WinPE) : on retire ce que cmd.exe
    interprète. `&`, `|`, `<`, `>` y enchaînent ou redirigent des commandes, `%`
    et `!` développent des variables, `^` échappe, les parenthèses ferment un bloc.
    Un libellé de client n'a besoin d'aucun d'eux."""
    return re.sub(r'[&|<>^%!"()\r\n]', "", str(s or ""))


jinja_env.filters["cmd_texte"] = _cmd_texte


def valider_texte_libre(valeur: str, champ: str) -> str:
    """Refuse les caractères de contrôle dans un champ libre (client, OU).

    Ces champs finissent dans des scripts : un retour à la ligne suffit à sortir
    d'une chaîne PowerShell `@' … '@` et à écrire la ligne suivante soi-même."""
    valeur = (valeur or "").strip()
    if re.search(r"[\x00-\x1f\x7f]", valeur):
        raise HTTPException(status_code=400, detail=f"{champ} : caractères de contrôle interdits (retour à la ligne, tabulation…).")
    return valeur


# ── Validation MAC ─────────────────────────────────────────────────────────────

MAC_REGEX = re.compile(r'^[0-9a-f]{12}$')

def validate_mac(raw: str) -> str:
    clean = raw.lower().replace(":", "").replace("-", "")
    if not MAC_REGEX.match(clean):
        raise HTTPException(status_code=400, detail=f"Format MAC invalide : {raw!r}")
    return clean


def _validate_mac_prefix(raw: str) -> str:
    """Normalise un préfixe MAC d'organisation : 4 octets hexa, sans séparateur.

    Vide = fonctionnalité désactivée. On refuse un préfixe multicast (bit de poids
    faible du 1er octet à 1) : ce serait une adresse source invalide, la machine
    perdrait le réseau.
    """
    clean = (raw or "").strip().lower().replace(":", "").replace("-", "")
    if not clean:
        return ""
    if len(clean) != 8 or not all(c in "0123456789abcdef" for c in clean):
        raise HTTPException(
            status_code=400,
            detail=f"Préfixe MAC invalide : {raw!r} — attendu 4 octets hexa (ex: 02aabbcc)",
        )
    if int(clean[:2], 16) & 0x01:
        raise HTTPException(
            status_code=400,
            detail=f"Préfixe MAC {raw!r} multicast — inutilisable comme adresse source",
        )
    return clean


# Les 3 derniers chiffres du hostname portent le numéro de poste.
HOSTNAME_SEQ_REGEX = re.compile(r"(\d{3})$")


_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def valider_hostname(nom: str, os_: str = "") -> str:
    """Un nom de machine utilisable — et inoffensif.

    Le nom est écrit tel quel dans les scripts de premier démarrage, qui tournent
    en root (ou SYSTEM). Sans contrôle, `srv$(commande)` faisait exécuter la
    commande sur la machine déployée : n'importe quel compte capable de créer une
    fiche — technicien, clé d'API, import CSV — obtenait ainsi un accès root.

    La règle est celle du DNS (RFC 1123), qui est aussi ce que Windows et Linux
    acceptent : lettres, chiffres, tirets, sans tiret aux bords. Windows limite
    en plus le nom NetBIOS à 15 caractères — au-delà, il le tronque en silence,
    et la jonction AD enregistre un autre nom que celui de la fiche.
    """
    nom = (nom or "").strip()
    apercu = nom[:40]
    if not _HOSTNAME_RE.match(nom):
        raise HTTPException(status_code=400, detail=(
            f"Nom de machine « {apercu} » invalide : lettres, chiffres et tirets uniquement, "
            f"sans tiret au début ni à la fin, 63 caractères au plus."))
    if nom.isdigit():
        raise HTTPException(status_code=400, detail=(
            f"Nom de machine « {apercu} » invalide : il ne peut pas être uniquement numérique."))
    if os_ == "windows" and len(nom) > 15:
        raise HTTPException(status_code=400, detail=(
            f"Nom de machine « {apercu} » trop long pour Windows : 15 caractères au plus "
            f"(il en a {len(nom)})."))
    return nom


def mac_from_hostname(hostname: str, mac_prefix: str) -> str:
    """MAC imposée par la convention du client, ou '' si elle ne s'applique pas.

    Les 3 derniers chiffres du hostname sont RECOPIÉS TELS QUELS dans les deux
    derniers octets, zéro-padés sur 4 — ce n'est pas une conversion décimale vers
    hexa : le poste 095 donne '0095' -> ...:00:95 et le poste 100 donne '0100' ->
    ...:01:00 (et non ...:00:64). Les chiffres 0-9 étant tous des caractères hexa
    valides, la correspondance est bijective de 000 à 999 et ne peut pas déborder.
    """
    if not mac_prefix:
        return ""
    match = HOSTNAME_SEQ_REGEX.search((hostname or "").strip())
    if not match:
        return ""
    return f"{mac_prefix}{match.group(1).rjust(4, '0')}"


# ── Schémas de requête ─────────────────────────────────────────────────────────

class WebhookNewMachine(SQLModel):
    """Payload simplifié pour créer une machine depuis un outil externe (GLPI, Jira, RMM...)."""
    mac: str
    hostname: str = ""
    client: str = ""
    os: str = "windows"
    organization_id: Optional[int] = None
    profile_id: Optional[int] = None

class MachinePatch(SQLModel):
    hostname: Optional[str] = None
    client: Optional[str] = None
    os: Optional[str] = None
    ou: Optional[str] = None
    # MAC de l'adaptateur USB-Ethernet. Chaîne vide = libérer explicitement le dongle
    # (le PATCH ignore les None, ils signifient "champ non fourni").
    deploy_mac: Optional[str] = None
    organization_id: Optional[int] = None
    profile_id: Optional[int] = None
    driver_pack_id: Optional[int] = None
    notes: Optional[str] = None
    user_name: Optional[str] = None
    user_email: Optional[str] = None
    supervised: Optional[bool] = None
    ip_cidr: Optional[str] = None
    gateway: Optional[str] = None
    dns_servers: Optional[str] = None

class ProfileCreate(SQLModel):
    # Même règle que ProfilePatch : un champ du modèle absent d'ici est accepté
    # par l'API puis jeté sans un mot. `laps_rotation_days` et `domain_config_id`
    # l'ont été à la création jusqu'au 24/09. Un test vérifie la couverture.
    name: str
    os: str
    laps_rotation_days: int = 0
    domain_config_id: Optional[int] = None
    locale: str = "fr_FR.UTF-8"
    keyboard: str = "fr"
    timezone: str = "Europe/Paris"
    default_user: str = "osiris"
    extra_packages: str = ""
    join_domain: bool = False
    domain: str = ""
    domain_join_user: str = ""
    domain_join_password: str = ""
    win_image: str = ""
    win_index: int = 1
    enable_bitlocker: bool = True
    bitlocker_pin: bool = False
    network_drives: str = ""
    printers: str = ""
    post_script: str = ""
    tv_suffix: str = ""
    app_ids: str = ""
    machine_type: str = "workstation"
    ssh_authorized_keys: str = ""
    ntp_servers: str = ""
    apt_mirror: str = ""
    apt_proxy: str = ""
    vm_vcpus: int = 2
    vm_ram_mb: int = 2048
    vm_disk_gb: int = 20
    vm_data_disk_gb: int = 0
    set_root_password: bool = False
    withsecure_profile_id: str = ""
    glpi_tag: str = ""

class ProfilePatch(SQLModel):
    # Tout champ du modele doit figurer ici. Pydantic IGNORE en silence ce qu'il
    # ne connait pas : un champ absent de cette classe se laisse modifier dans
    # l'interface, part dans la requete, et disparait sans le moindre message.
    # C'est ce qui arrivait a `laps_rotation_days` — affiche, modifiable, et
    # jamais enregistre — et a `os`, qui enfermait toute copie de profil dans
    # l'OS de sa source. Un test verifie desormais la couverture complete.
    name: Optional[str] = None
    os: Optional[str] = None
    laps_rotation_days: Optional[int] = None
    domain_config_id: Optional[int] = None   # 0 = détacher (None veut dire « inchangé »)
    locale: Optional[str] = None
    keyboard: Optional[str] = None
    timezone: Optional[str] = None
    default_user: Optional[str] = None
    extra_packages: Optional[str] = None
    join_domain: Optional[bool] = None
    domain: Optional[str] = None
    domain_join_user: Optional[str] = None
    domain_join_password: Optional[str] = None
    win_image: Optional[str] = None
    win_index: Optional[int] = None
    enable_bitlocker: Optional[bool] = None
    bitlocker_pin: Optional[bool] = None
    network_drives: Optional[str] = None
    printers: Optional[str] = None
    post_script: Optional[str] = None
    tv_suffix: Optional[str] = None
    app_ids: Optional[str] = None
    machine_type: Optional[str] = None
    ssh_authorized_keys: Optional[str] = None
    ntp_servers: Optional[str] = None
    apt_mirror: Optional[str] = None
    apt_proxy: Optional[str] = None
    vm_vcpus: Optional[int] = None
    vm_ram_mb: Optional[int] = None
    vm_disk_gb: Optional[int] = None
    vm_data_disk_gb: Optional[int] = None
    set_root_password: Optional[bool] = None
    withsecure_profile_id: Optional[str] = None
    glpi_tag: Optional[str] = None

class LoginRequest(SQLModel):
    email: str
    password: str

class PasswordChange(SQLModel):
    current_password: str
    new_password: str

class OrgCreate(SQLModel):
    name: str
    slug: str

class UserCreate(SQLModel):
    email: str
    password: str
    role: str = "technician"


# ── Admin par défaut au démarrage ──────────────────────────────────────────────

def _seed_admin():
    """Crée un admin par défaut si aucun utilisateur n'existe en base."""
    with Session(engine) as session:
        if session.exec(select(User)).first():
            return
        # Le contrôle est ici, et pas au chargement du module : sur une
        # installation déjà peuplée, ADMIN_PASSWORD ne sert à rien et refuser de
        # démarrer pour cette raison serait absurde. C'est au moment précis où
        # l'on s'apprête à créer un compte administrateur qu'un mot de passe
        # publiquement connu devient une porte ouverte.
        if ADMIN_PASSWORD == "changeme":
            raise RuntimeError(
                "ADMIN_PASSWORD absente de .env : refus de créer le compte "
                "administrateur avec le mot de passe d'exemple, qui est "
                "publiquement connu. La renseigner puis redémarrer."
            )
        admin = User(
            email=ADMIN_EMAIL,
            hashed_password=hash_password(ADMIN_PASSWORD),
            role="admin",
        )
        session.add(admin)
        session.commit()
        print(f"[OSIRIS] Admin créé : {ADMIN_EMAIL} — changez le mot de passe !")
        # AVERTIR, pas refuser : ce code tourne au démarrage de l'API, et faire
        # échouer le service parce qu'un `.env` existant porte un mot de passe
        # court transformerait un durcissement en panne de production. Le compte
        # est créé, la faiblesse est nommée, l'exploitant tranche.
        try:
            valider_force_mot_de_passe(ADMIN_PASSWORD, ADMIN_EMAIL)
        except HTTPException as faible:
            print(f"[OSIRIS] ATTENTION — le mot de passe administrateur initial est "
                  f"faible : {faible.detail}")


def _seed_default_profiles():
    """Crée un profil par défaut pour chaque OS si aucun profil n'existe."""
    with Session(engine) as session:
        if session.exec(select(Profile)).first():
            return
        session.add(Profile(name="Ubuntu — par défaut",  os="ubuntu"))
        session.add(Profile(name="Debian — par défaut",  os="debian"))
        session.add(Profile(name="Windows — par défaut", os="windows", locale="fr-FR"))
        session.add(Profile(name="Ubuntu Server — par défaut", os="ubuntu", machine_type="server", enable_bitlocker=False))
        session.add(Profile(name="Debian Server — par défaut", os="debian", machine_type="server", enable_bitlocker=False))
        # Windows Server : jamais BitLocker par défaut, pas de jonction domaine auto.
        # win_index=2 = édition "Standard (Desktop Experience)" typique des ISO Server.
        # win_image reste vide : l'admin le renseigne avec le wim_name de son image Server
        # (ex. "server2022.wim") une fois l'ISO Server ajoutée dans OSIRIS.
        session.add(Profile(name="Windows Server — par défaut", os="windows", locale="fr-FR",
                            machine_type="server", enable_bitlocker=False,
                            join_domain=False, win_index=2))
        session.commit()
        print("[OSIRIS] Profils par défaut créés")


_SEED_APPS = [
    {"name": "Google Chrome",        "winget_id": "Google.Chrome",                        "apt_package": "google-chrome-stable", "category": "browser",  "icon": "🌐"},
    {"name": "Mozilla Firefox",      "winget_id": "Mozilla.Firefox",                      "apt_package": "firefox",              "category": "browser",  "icon": "🦊"},
    {"name": "7-Zip",                "winget_id": "7zip.7zip",                            "apt_package": "p7zip-full",           "category": "tools",    "icon": "🗜️"},
    {"name": "VLC",                  "winget_id": "VideoLAN.VLC",                         "apt_package": "vlc",                  "category": "media",    "icon": "🎬"},
    {"name": "LibreOffice",          "winget_id": "TheDocumentFoundation.LibreOffice",    "apt_package": "libreoffice",          "category": "office",   "icon": "📄"},
    {"name": "Notepad++",            "winget_id": "Notepad++.Notepad++",                  "apt_package": "",                     "category": "dev",      "icon": "📝"},
    {"name": "PDF24",                "winget_id": "geeksoftwareGmbH.PDF24Creator",        "apt_package": "",                     "category": "tools",    "icon": "📑"},
    {"name": "Zoom",                 "winget_id": "Zoom.Zoom",                            "apt_package": "",                     "category": "comm",     "icon": "📹"},
    {"name": "Bitwarden",            "winget_id": "Bitwarden.Bitwarden",                  "apt_package": "bitwarden",            "category": "security", "icon": "🔐"},
    {"name": "Paint.NET",            "winget_id": "dotPDN.PaintDotNet",                   "apt_package": "",                     "category": "tools",    "icon": "🎨"},
    {"name": "Teams",                "winget_id": "Microsoft.Teams",                      "apt_package": "",                     "category": "comm",     "icon": "💬"},
    {"name": "Signal",               "winget_id": "OpenWhisperSystems.Signal",            "apt_package": "signal-desktop",       "category": "comm",     "icon": "🔒"},
    {"name": "TeamViewer",           "winget_id": "TeamViewer.TeamViewer",                "apt_package": "teamviewer-host",      "category": "remote",   "icon": "👥",
     "linux_source": "deb", "linux_repo": "https://download.teamviewer.com/download/linux/teamviewer-host_amd64.deb"},
    {"name": "Microsoft 365 (abonnement)", "winget_id": "Microsoft.Office",              "apt_package": "",                     "category": "office",   "icon": "🏢"},
    {"name": "Office 2021 (volume)", "winget_id": "",                                     "apt_package": "",                     "category": "office",   "icon": "🏢", "install_type": "exe", "installer_file": "setup_office2021.exe", "installer_config_file": "conf_office2021.xml", "install_args": "/configure conf_office2021.xml", "detect_name": "Office LTSC"},
    {"name": "Adobe Acrobat Reader", "winget_id": "Adobe.Acrobat.Reader.64-bit",          "apt_package": "",                     "category": "tools",    "icon": "📋"},
    {"name": "Audacity",             "winget_id": "Audacity.Audacity",                    "apt_package": "audacity",             "category": "media",    "icon": "🎙️"},
    {"name": "VS Code",              "winget_id": "Microsoft.VisualStudioCode",           "apt_package": "",                     "category": "dev",      "icon": "💻"},
    {"name": "Java OpenJDK 21",      "winget_id": "Eclipse.Temurin.21",                   "apt_package": "openjdk-21-jre",       "category": "tools",    "icon": "☕"},
    {"name": ".NET Runtime 8",       "winget_id": "Microsoft.DotNet.DesktopRuntime.8",    "apt_package": "",                     "category": "tools",    "icon": "⚡"},
    {"name": "Nextcloud Client",     "winget_id": "Nextcloud.Nextcloud",                  "apt_package": "nextcloud-desktop",    "category": "office",   "icon": "☁️"},
    {"name": "NetExplorer",          "winget_id": "NetExplorer.NetExplorer",              "apt_package": "",                     "category": "office",   "icon": "📁"},
    {"name": "Citrix Workspace",     "winget_id": "Citrix.Workspace",                     "apt_package": "",                     "category": "remote",   "icon": "🖥️"},
    {"name": "OpenVPN",              "winget_id": "OpenVPNTechnologies.OpenVPN",          "apt_package": "openvpn",              "category": "security", "icon": "🔑"},
    {"name": "WithSecure",           "winget_id": "",                                     "apt_package": "",                     "category": "security", "icon": "🛡️", "install_type": "msi", "installer_file": "ElementsAgentOfflineInstaller.msi", "install_args": f"/qn VOUCHER={licences.MARQUEUR_CLE} LANGUAGE=fr PROFILE_ID={licences.MARQUEUR_PROFIL} UNIQUE_SIGNUP_ID=smbios"},
    # Services serveur (apt uniquement)
    {"name": "Docker",               "winget_id": "",    "apt_package": "docker.io",                    "category": "server",   "icon": "🐳"},
    {"name": "Nginx",                "winget_id": "",    "apt_package": "nginx",                        "category": "server",   "icon": "🌐"},
    {"name": "Apache2",              "winget_id": "",    "apt_package": "apache2",                      "category": "server",   "icon": "🪶"},
    {"name": "PostgreSQL",           "winget_id": "",    "apt_package": "postgresql",                   "category": "server",   "icon": "🐘"},
    {"name": "MariaDB",              "winget_id": "",    "apt_package": "mariadb-server",               "category": "server",   "icon": "🦭"},
    {"name": "Redis",                "winget_id": "",    "apt_package": "redis-server",                 "category": "server",   "icon": "🔴"},
    {"name": "Fail2ban",             "winget_id": "",    "apt_package": "fail2ban",                     "category": "server",   "icon": "🚫"},
    {"name": "UFW",                  "winget_id": "",    "apt_package": "ufw",                          "category": "server",   "icon": "🧱"},
    {"name": "Certbot (Nginx)",      "winget_id": "",    "apt_package": "python3-certbot-nginx",        "category": "server",   "icon": "🔒"},
    {"name": "Node Exporter",        "winget_id": "",    "apt_package": "prometheus-node-exporter",     "category": "server",   "icon": "📊"},
    {"name": "WireGuard",            "winget_id": "",    "apt_package": "wireguard",                    "category": "server",   "icon": "🔑"},
    {"name": "Netdata",              "winget_id": "",    "apt_package": "netdata",                      "category": "server",   "icon": "📈"},
]

# ── Logiciels des postes Linux (liste ISO 27001 du 27/11) ─────────────────────
# Sources verifiees le 27/11 pour Ubuntu 26.04 : depots d'editeurs quand ils
# existent (mis a jour automatiquement, cf. firstboot), snaps sinon.
_DEPOT = "deb [arch=amd64 signed-by={cle}] "
_SEED_APPS_LINUX = [
    {"name": "Google Chrome Canary", "apt_package": "google-chrome-canary", "category": "browser", "icon": "🐤",
     "linux_source": "depot", "linux_repo": _DEPOT + "https://dl.google.com/linux/chrome/deb/ stable main",
     "linux_repo_key": "https://dl.google.com/linux/linux_signing_key.pub"},
    {"name": "Brave", "apt_package": "brave-browser", "category": "browser", "icon": "🦁",
     "linux_source": "depot", "linux_repo": _DEPOT + "https://brave-browser-apt-release.s3.brave.com/ stable main",
     "linux_repo_key": "https://brave-browser-apt-release.s3.brave.com/brave-browser-archive-keyring.gpg"},
    {"name": "Chromium", "apt_package": "chromium", "category": "browser", "icon": "🌐", "linux_source": "snap"},
    {"name": "GitHub CLI (gh)", "apt_package": "gh", "category": "dev", "icon": "🐙",
     "linux_source": "depot", "linux_repo": _DEPOT + "https://cli.github.com/packages stable main",
     "linux_repo_key": "https://cli.github.com/packages/githubcli-archive-keyring.gpg"},
    {"name": "Sublime Text", "apt_package": "sublime-text", "category": "dev", "icon": "📝",
     "linux_source": "depot", "linux_repo": "deb [signed-by={cle}] https://download.sublimetext.com/ apt/stable/",
     "linux_repo_key": "https://download.sublimetext.com/sublimehq-pub.gpg"},
    {"name": "Ansible", "apt_package": "ansible", "category": "dev", "icon": "🅰️",
     "linux_source": "depot", "linux_repo": "ppa:ansible/ansible"},
    {"name": "DBeaver", "apt_package": "dbeaver-ce", "category": "dev", "icon": "🦫",
     "linux_source": "snap", "snap_classic": True},
    {"name": "PhpStorm (licence)", "apt_package": "phpstorm", "category": "dev", "icon": "🐘",
     "linux_source": "snap", "snap_classic": True},
    {"name": "Postman", "apt_package": "postman", "category": "dev", "icon": "📮", "linux_source": "snap"},
    {"name": "Obsidian", "apt_package": "obsidian", "category": "office", "icon": "💎",
     "linux_source": "snap", "snap_classic": True},
    {"name": "Spotify", "apt_package": "spotify", "category": "media", "icon": "🎵", "linux_source": "snap"},
    {"name": "FileZilla", "apt_package": "filezilla", "category": "tools", "icon": "📂"},
    {"name": "Flameshot", "apt_package": "flameshot", "category": "tools", "icon": "📸"},
    {"name": "Tilix", "apt_package": "tilix", "category": "tools", "icon": "🖥️"},
    {"name": "Outils en ligne de commande", "apt_package": "curl wget htop jq tree make nano wl-clipboard",
     "category": "tools", "icon": "🧰"},
    {"name": "Client PostgreSQL (psql)", "apt_package": "postgresql-client", "category": "dev", "icon": "🐘"},
    {"name": "Python 3 (pip, venv)", "apt_package": "python3 python3-pip python3-venv", "category": "dev", "icon": "🐍"},
    {"name": "Node.js (npm, yarn, pnpm)", "apt_package": "nodejs npm node-corepack", "category": "dev", "icon": "🟩",
     "linux_post_install": "corepack enable"},
    {"name": "Rust (rustc, cargo)", "apt_package": "rustc cargo", "category": "dev", "icon": "🦀"},
    {"name": "VirtualBox", "apt_package": "virtualbox", "category": "dev", "icon": "📦"},
    {"name": "DisplayLink", "apt_package": "displaylink-driver", "category": "tools", "icon": "🖥️",
     "linux_source": "deb",
     "linux_repo": "https://www.synaptics.com/sites/default/files/Ubuntu/pool/stable/main/all/synaptics-repository-keyring.deb",
     # Le .deb ne pose que le depot de Synaptics ; le pilote vient de ce depot.
     # Constate au banc le 27/11 (Ubuntu 26.04) : le pilote 6.4 ne compile plus
     # evdi, il tire le module precompile d'Ubuntu, qui n'existe que pour le
     # noyau OEM, installe au passage et mis PAR DEFAUT au prochain demarrage.
     # evdi est alors charge des l'initramfs avec 4 ecrans virtuels : l'ecran du
     # PIN (Plymouth) s'affiche dessus et se brouille. Il en est ecarte (charge
     # apres, par modules-load.d) ; le controle vise le noyau du PROCHAIN
     # demarrage, pas celui qui tourne pendant l'installation.
     "linux_post_install": "printf 'omit_drivers+=\" evdi \"\\n' > /etc/dracut.conf.d/60-osiris-evdi-hors-initramfs.conf\n"
                           "apt-get update -qq && apt-get install -y displaylink-driver > /dev/null 2>&1\n"
                           "_noyau=$(basename \"$(readlink -f /boot/vmlinuz)\" | sed 's/^vmlinuz-//')\n"
                           "if modinfo -k \"$_noyau\" evdi > /dev/null 2>&1; then _log \"DisplayLink : module evdi pret pour le noyau $_noyau\"; "
                           "else _log \"ECHEC : DisplayLink sans module evdi pour le noyau $_noyau\"; fi"},
    {"name": "Agent GLPI", "apt_package": "glpi-agent", "category": "security", "icon": "🗂️",
     "linux_source": "deb",
     "linux_repo": "https://github.com/glpi-project/glpi-agent/releases/download/1.21/glpi-agent_1.21-1_all.deb",
     # Adresse d'EXEMPLE : la vraie se saisit dans le catalogue (interface).
     "linux_post_install": "printf 'server = https://glpi.example.com/front/inventory.php\\n' "
                           "> /etc/glpi-agent/conf.d/osiris.cfg\n"
                           "systemctl enable --now glpi-agent > /dev/null 2>&1\n"
                           "systemctl restart glpi-agent\n"
                           "glpi-agent --force > /dev/null 2>&1 && _log \"GLPI : premier inventaire envoye\" "
                           "|| _log \"AVERTISSEMENT : premier inventaire GLPI en echec\""},
    {"name": "nvm (par personne)", "apt_package": "nvm", "category": "dev", "icon": "🟢",
     "linux_source": "utilisateur",
     "linux_user_script": "curl -fsSL https://raw.githubusercontent.com/nvm-sh/nvm/v0.41.0/install.sh | bash"},
    {"name": "Claude Code (par personne)", "apt_package": "claude-code", "category": "dev", "icon": "✳️",
     "linux_source": "utilisateur",
     "linux_user_script": "curl -fsSL https://claude.ai/install.sh | bash"},
]

# Entrees anciennes du catalogue, Windows + Linux, dont la partie Linux est
# completee : SEULEMENT si elle est encore celle d'origine (une entree retouchee
# a la main dans l'interface n'est jamais ecrasee).
_COMPLETER_LINUX = {
    "Google Chrome": ({"apt_package": "google-chrome-stable", "linux_source": "apt", "linux_repo": ""},
                      {"linux_source": "depot",
                       "linux_repo": _DEPOT + "https://dl.google.com/linux/chrome/deb/ stable main",
                       "linux_repo_key": "https://dl.google.com/linux/linux_signing_key.pub"}),
    "VS Code": ({"apt_package": "", "linux_source": "apt", "linux_repo": ""},
                {"apt_package": "code", "linux_source": "depot",
                 "linux_repo": _DEPOT + "https://packages.microsoft.com/repos/code stable main",
                 "linux_repo_key": "https://packages.microsoft.com/keys/microsoft.asc"}),
    "Teams": ({"apt_package": "", "linux_source": "apt", "linux_repo": ""},
              {"apt_package": "teams-for-linux", "linux_source": "snap"}),
    "Docker": ({"apt_package": "docker.io", "linux_source": "apt", "linux_repo": ""},
               {"apt_package": "docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin",
                "linux_source": "depot",
                "linux_repo": _DEPOT + "https://download.docker.com/linux/ubuntu {codename} stable",
                "linux_repo_key": "https://download.docker.com/linux/ubuntu/gpg"}),
}


def _seed_apps():
    """Insère les apps manquantes (idempotent — vérifie par nom) et complète la
    partie Linux des anciennes entrées restées d'origine."""
    with Session(engine) as session:
        existantes = {a.name: a for a in session.exec(select(Application)).all()}
        added = completed = 0
        for a in _SEED_APPS + _SEED_APPS_LINUX:
            if a["name"] not in existantes:
                session.add(Application(**a))
                added += 1
        for nom, (origine, cible) in _COMPLETER_LINUX.items():
            app_obj = existantes.get(nom)
            if app_obj and all((getattr(app_obj, k) or "") == v for k, v in origine.items()):
                for k, v in cible.items():
                    setattr(app_obj, k, v)
                session.add(app_obj)
                completed += 1
        if added or completed:
            session.commit()
            print(f"[OSIRIS] catalogue : {added} application(s) ajoutée(s), {completed} complétée(s) pour Linux")


# ── Audit log ─────────────────────────────────────────────────────────────────

def _log(session: Session, user: User, action: str,
         target_mac: str | None = None, details: dict | None = None):
    """Ajoute une entrée d'audit dans la session courante (sans commit — le appelant commit)."""
    session.add(AuditLog(
        user_id=user.id,
        user_email=user.email,
        action=action,
        target_mac=target_mac,
        details=json.dumps(details, ensure_ascii=False) if details else None,
    ))


async def _send_webhook(url: str, machine: Machine, status: str):
    """Envoie une notification webhook compatible Teams / Slack / Discord / Make / n8n."""
    if not url:
        return
    icons = {"deployed": "✅", "failed": "❌", "deploying": "🔄", "pending": "⏳"}
    icon  = icons.get(status, "ℹ️")
    labels = {"deployed": "déployée", "failed": "échec", "deploying": "en cours", "pending": "en attente"}
    label  = labels.get(status, status)
    text = f"{icon} **{machine.hostname}** — {label} ({machine.os.upper()} · {machine.client})"
    payload = {
        # Champ "text" : compatibilité Teams / Slack / Discord (message lisible)
        "text": text,
        # Champs structurés : utilisables par Make, Zapier, n8n, scripts
        "event": f"machine.{status}",
        "hostname": machine.hostname,
        "mac": machine.mac,
        "client": machine.client,
        "os": machine.os,
        "hw_model": machine.hw_model,
        "hw_ram_gb": machine.hw_ram_gb,
        "hw_serial": machine.hw_serial,
        "osiris_url": OSIRIS_BASE_URL,
    }
    try:
        import urllib.request as _req
        data = json.dumps(payload).encode()
        req  = _req.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        _req.urlopen(req, timeout=5)
    except Exception:
        pass  # les webhooks sont best-effort


def _signaler_tunnel_ferme(session: Session, machine: Machine) -> None:
    """Prévient dans le journal du déploiement qu'il va échouer à la jonction.

    Les tunnels ne restent plus ouverts en permanence : lancer un poste à joindre au
    domaine en oubliant d'ouvrir celui de son organisation est désormais l'erreur
    attendue. Le dire dès le démarrage PXE, pas après 40 min sur un 0x54b."""
    if not machine.organization_id or not machine.profile_id:
        return
    profil = session.get(Profile, machine.profile_id)
    if not profil or not profil.join_domain:
        return
    tunnel = session.exec(
        select(VpnTunnel).where(VpnTunnel.organization_id == machine.organization_id)).first()
    if not tunnel or not tunnel.enabled or tunnel.status == "active":
        return
    _append_log_line(session, machine.mac, machine.deploy_log_run, _stamp(
        f"ATTENTION : le tunnel VPN « {tunnel.name} » est fermé — la jonction au "
        f"domaine échouera. L'ouvrir maintenant dans Administration › Tunnels VPN : "
        f"l'installation a le temps, la jonction n'a lieu qu'au premier démarrage."))


def _record_deploy_event(session: Session, machine: Machine, status: str):
    """Enregistre un événement de déploiement (sans commit)."""
    profile_name = ""
    if machine.profile_id:
        p = session.get(Profile, machine.profile_id)
        if p:
            profile_name = p.name
    session.add(DeploymentEvent(
        mac=machine.mac,
        hostname=machine.hostname,
        status=status,
        os=machine.os,
        profile_name=profile_name,
    ))


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.get("/")
def read_root():
    return {"status": "Osiris API v2026"}


# ── Auth ───────────────────────────────────────────────────────────────────────

@app.post("/auth/login")
@limiter.limit("5/minute")
def login(request: Request, body: LoginRequest):
    with Session(engine) as session:
        user = session.exec(select(User).where(User.email == body.email)).first()
        if not user or not verify_password(body.password, user.hashed_password):
            raise HTTPException(status_code=401, detail="Email ou mot de passe incorrect")
        _log(session, user, "login")
        session.commit()
        user_id, user_role, user_email = user.id, user.role, user.email
        has_totp = bool(user.totp_secret)
    if has_totp:
        from auth import create_temp_token
        temp = create_temp_token(str(user_id))
        return {"totp_required": True, "temp_token": temp}
    token = create_token({"sub": str(user_id), "role": user_role, "email": user_email})
    return {"access_token": token, "token_type": "bearer", "role": user_role, "email": user_email}


@app.get("/auth/me")
def me(current_user: User = Depends(get_current_user)):
    return {"id": current_user.id, "email": current_user.email, "role": current_user.role}


@app.patch("/auth/me/password")
def change_password(body: PasswordChange, current_user: User = Depends(get_current_user)):
    if not verify_password(body.current_password, current_user.hashed_password):
        raise HTTPException(status_code=401, detail="Mot de passe actuel incorrect")
    # Après la vérification de l'ancien : inutile de renseigner un attaquant sur
    # la politique tant qu'il n'a pas prouvé qu'il est déjà dans la place.
    valider_force_mot_de_passe(body.new_password, current_user.email)
    if body.new_password == body.current_password:
        raise HTTPException(status_code=400, detail=(
            "Le nouveau mot de passe est identique à l'ancien — changer de mot de "
            "passe après une fuite suppose qu'il change vraiment."))
    with Session(engine) as session:
        user = session.get(User, current_user.id)
        user.hashed_password = hash_password(body.new_password)
        session.add(user)
        # Un changement de mot de passe ne laissait AUCUNE trace. C'est pourtant
        # le geste qu'on veut pouvoir dater : c'est ce que fait un opérateur
        # après une fuite — et aussi, exactement, ce que fait quelqu'un qui vient
        # de prendre un compte et veut y rester. Sans cette ligne, l'audit ne
        # montre que la connexion, identique dans les deux cas.
        #
        # Le mot de passe lui-même n'a évidemment rien à faire ici : la ligne dit
        # QUI et QUAND, ce qui suffit à lever un doute ou à en confirmer un.
        _log(session, user, "change_password")
        session.commit()
    return {"detail": "Mot de passe mis à jour"}


# ── Organisations ──────────────────────────────────────────────────────────────

def _org_dict(o: Organization) -> dict:
    # bios_password jamais renvoye en clair : seul un booleen dit s'il est defini.
    return {"id": o.id, "name": o.name, "slug": o.slug,
            "webhook_url": o.webhook_url, "zabbix_server": o.zabbix_server,
            "mac_prefix": o.mac_prefix, "has_bios_password": bool(o.bios_password),
            # Cle WithSecure : jamais en clair, mais ses 4 derniers caracteres
            # permettent de verifier d'un coup d'oeil que c'est celle du client.
            "has_withsecure_voucher": bool(o.withsecure_voucher),
            "withsecure_voucher_fin": decrypt(o.withsecure_voucher)[-4:] if o.withsecure_voucher else "",
            "withsecure_profile_id": o.withsecure_profile_id,
            # ID d'affectation TeamViewer : même règle, secret jamais réaffiché.
            "has_teamviewer_assignment": bool(o.teamviewer_assignment),
            "teamviewer_assignment_fin": decrypt(o.teamviewer_assignment)[-4:] if o.teamviewer_assignment else "",
            "glpi_tag": o.glpi_tag}


@app.get("/organizations", dependencies=[Depends(get_current_user)])
def get_organizations():
    with Session(engine) as session:
        orgs = session.exec(select(Organization)).all()
        return [_org_dict(o) for o in orgs]


@app.post("/organizations", status_code=201)
def create_organization(body: OrgCreate, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        if session.exec(select(Organization).where(Organization.slug == body.slug)).first():
            raise HTTPException(status_code=400, detail="Ce slug est déjà utilisé")
        org = Organization(name=body.name, slug=body.slug)
        session.add(org)
        _log(session, current_user, "create_org", details={"name": body.name, "slug": body.slug})
        session.commit()
        session.refresh(org)
        return _org_dict(org)


@app.patch("/organizations/{org_id}")
async def patch_organization(org_id: int, request: Request, current_user: User = Depends(require_admin)):
    """Met à jour les champs d'une organisation (ex: webhook_url, zabbix_server)."""
    data = await request.json()
    with Session(engine) as session:
        org = session.get(Organization, org_id)
        if not org:
            raise HTTPException(status_code=404, detail="Organisation introuvable")
        if "webhook_url" in data:
            org.webhook_url = data["webhook_url"]
        if "zabbix_server" in data:
            org.zabbix_server = (data["zabbix_server"] or "").strip()
        if "mac_prefix" in data:
            org.mac_prefix = _validate_mac_prefix(data["mac_prefix"])
        # Chaine vide = effacement explicite du mot de passe BIOS (le champ n'est
        # envoye par l'UI que s'il a ete modifie, cf. patch partiel des fiches).
        if "bios_password" in data:
            org.bios_password = encrypt(data["bios_password"]) if data["bios_password"] else ""
        # Licence WithSecure : chaine vide = effacement explicite, comme le BIOS.
        try:
            if "withsecure_voucher" in data:
                cle = licences.normaliser_cle(data["withsecure_voucher"])
                org.withsecure_voucher = encrypt(cle) if cle else ""
            if "withsecure_profile_id" in data:
                org.withsecure_profile_id = licences.normaliser_profil(data["withsecure_profile_id"])
            if "teamviewer_assignment" in data:
                tv = licences.normaliser_affectation_tv(data["teamviewer_assignment"])
                org.teamviewer_assignment = encrypt(tv) if tv else ""
                # Qui a posé ou retiré l'ID, et quand : l'ID ouvre l'inscription de
                # postes dans le compte TeamViewer du client. Jamais l'ID lui-même.
                _log(session, current_user, "update_org_teamviewer",
                     details={"organisation": org.name, "id_defini": bool(tv)})
            if "glpi_tag" in data:
                org.glpi_tag = normaliser_etiquette_glpi(data["glpi_tag"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if "name" in data:
            org.name = data["name"]
        session.add(org)
        session.commit()
        session.refresh(org)
        return _org_dict(org)


@app.delete("/organizations/{org_id}", status_code=204)
def delete_organization(org_id: int, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        org = session.get(Organization, org_id)
        if not org:
            raise HTTPException(status_code=404, detail="Organisation introuvable")
        # La base refuse de supprimer une organisation encore référencée : l'API
        # rendait alors un 500 opaque, et l'interface, qui ne le vérifiait pas,
        # annonçait « Organisation supprimée » sur une organisation toujours là.
        # On dit ce qui la retient, pour que l'opérateur sache quoi détacher.
        rattaches = [
            (len(session.exec(select(modele.id).where(modele.organization_id == org_id)).all()), nom)
            for modele, nom in ((Machine, "machine(s)"), (DomainConfig, "domaine(s) AD"),
                                (VpnTunnel, "tunnel(s) VPN"), (Hypervisor, "hyperviseur(s)"))
        ]
        rattaches = [f"{n} {nom}" for n, nom in rattaches if n]
        if rattaches:
            raise HTTPException(
                status_code=409,
                detail=f"{org.name} est encore rattachée à : {', '.join(rattaches)}. "
                       "Les détacher ou les supprimer d'abord.")
        _log(session, current_user, "delete_org", details={"name": org.name, "slug": org.slug})
        session.delete(org)
        session.commit()


# ── Domaines AD par organisation ───────────────────────────────────────────────

class DomainConfigCreate(SQLModel):
    organization_id: int
    name: str
    domain: str
    join_user: str = ""
    join_password: str = ""
    default_ou: str = ""
    wifi_ssid: str = ""
    wifi_password: str = ""
    linux_sudo_group: str = ""
    linux_docker_group: str = ""

class DomainConfigPatch(SQLModel):
    name: Optional[str] = None
    domain: Optional[str] = None
    join_user: Optional[str] = None
    join_password: Optional[str] = None
    default_ou: Optional[str] = None
    wifi_ssid: Optional[str] = None
    wifi_password: Optional[str] = None
    linux_sudo_group: Optional[str] = None
    linux_docker_group: Optional[str] = None

def _groupe_sudo_valide(nom: str) -> str:
    """Nom de groupe AD pour sudoers, en minuscules (sssd les rend ainsi).

    Le nom finit dans /etc/sudoers.d : seul un nom simple est accepte, sinon un
    caractere special y ecrirait une autre regle (ou casserait sudo).
    """
    nom = (nom or "").strip().lower()
    if nom and not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", nom):
        raise HTTPException(status_code=422, detail=(
            "Groupe sudo Linux : lettres, chiffres, point, tiret ou souligne uniquement "
            "(nom du groupe AD sans domaine, ex. hc-g-sudo)"))
    return nom

@app.get("/domain-configs", dependencies=[Depends(get_current_user)])
def get_domain_configs(org_id: Optional[int] = None):
    with Session(engine) as session:
        query = select(DomainConfig)
        if org_id is not None:
            query = query.where(DomainConfig.organization_id == org_id)
        configs = session.exec(query).all()
        return [
            {
                "id": c.id, "organization_id": c.organization_id, "name": c.name,
                "domain": c.domain, "join_user": c.join_user, "default_ou": c.default_ou,
                "wifi_ssid": c.wifi_ssid, "has_wifi_password": bool(c.wifi_password),
                "linux_sudo_group": c.linux_sudo_group,
                "linux_docker_group": c.linux_docker_group,
                # join_password / wifi_password jamais retournes en clair
            }
            for c in configs
        ]

@app.post("/domain-configs", status_code=201)
def create_domain_config(data: DomainConfigCreate, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        cfg = DomainConfig(
            organization_id=data.organization_id,
            name=data.name,
            domain=data.domain,
            join_user=data.join_user,
            join_password=encrypt(data.join_password) if data.join_password else "",
            default_ou=data.default_ou,
            wifi_ssid=data.wifi_ssid,
            wifi_password=encrypt(data.wifi_password) if data.wifi_password else "",
            linux_sudo_group=_groupe_sudo_valide(data.linux_sudo_group),
            linux_docker_group=_groupe_sudo_valide(data.linux_docker_group),
        )
        session.add(cfg)
        session.commit()
        session.refresh(cfg)
        return {"id": cfg.id, "name": cfg.name, "domain": cfg.domain, "join_user": cfg.join_user, "default_ou": cfg.default_ou, "wifi_ssid": cfg.wifi_ssid}

@app.patch("/domain-configs/{cfg_id}")
def update_domain_config(cfg_id: int, data: DomainConfigPatch, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        cfg = session.get(DomainConfig, cfg_id)
        if not cfg:
            raise HTTPException(status_code=404, detail="Configuration introuvable")
        if data.name is not None: cfg.name = data.name
        if data.domain is not None: cfg.domain = data.domain
        if data.join_user is not None: cfg.join_user = data.join_user
        if data.join_password is not None: cfg.join_password = encrypt(data.join_password) if data.join_password else ""
        if data.default_ou is not None: cfg.default_ou = data.default_ou
        if data.wifi_ssid is not None: cfg.wifi_ssid = data.wifi_ssid
        if data.linux_sudo_group is not None:
            cfg.linux_sudo_group = _groupe_sudo_valide(data.linux_sudo_group)
        if data.linux_docker_group is not None:
            cfg.linux_docker_group = _groupe_sudo_valide(data.linux_docker_group)
        if data.wifi_password is not None and data.wifi_password != "":
            cfg.wifi_password = encrypt(data.wifi_password)
        session.add(cfg)
        session.commit()
        return {"detail": "ok"}

@app.delete("/domain-configs/{cfg_id}", status_code=204)
def delete_domain_config(cfg_id: int, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        cfg = session.get(DomainConfig, cfg_id)
        if not cfg:
            raise HTTPException(status_code=404, detail="Configuration introuvable")
        session.delete(cfg)
        session.commit()


# ── Tunnels VPN clients (routage site-à-site) ───────────────────────────────────

class VpnTunnelCreate(SQLModel):
    organization_id: int
    name: str
    ovpn_config: str
    remote_dns: str = ""
    route_cidr: str = ""
    vpn_username: str = ""
    vpn_password: str = ""
    requires_totp: bool = False
    enabled: bool = True

class VpnTunnelPatch(SQLModel):
    name: Optional[str] = None
    ovpn_config: Optional[str] = None
    remote_dns: Optional[str] = None
    route_cidr: Optional[str] = None
    vpn_username: Optional[str] = None
    vpn_password: Optional[str] = None
    requires_totp: Optional[bool] = None
    enabled: Optional[bool] = None

VPN_DUREES_HEURES = (1, 2, 4, 8, 12)   # proposées à l'ouverture ; 4 h par défaut

class VpnTunnelApply(SQLModel):
    totp_code: Optional[str] = None
    duree_heures: int = int(vpn.DUREE_PAR_DEFAUT.total_seconds() // 3600)

class VpnTunnelExtend(SQLModel):
    heures: int = 1

def _serialize_vpn_tunnel(t: VpnTunnel) -> dict:
    return {
        "id": t.id, "organization_id": t.organization_id, "name": t.name, "slug": t.slug,
        "has_config": bool(t.ovpn_config), "remote_dns": t.remote_dns, "route_cidr": t.route_cidr,
        "vpn_username": t.vpn_username, "has_password": bool(t.vpn_password), "requires_totp": t.requires_totp,
        "enabled": t.enabled, "status": t.status, "last_applied_at": t.last_applied_at,
        "expires_at": t.expires_at, "closed_at": t.closed_at, "close_reason": t.close_reason,
        "inactivite_min": int(vpn.delai_inactivite().total_seconds() // 60),
        "durees_heures": list(VPN_DUREES_HEURES),
    }

# ── Pilotes réseau de WinPE (Administration > Drivers) ────────────────────────
# WinPE ne connaît pas toutes les cartes réseau : sans pilote, le PC s'arrête sur
# « pas de réseau ». Ceux qu'on ajoute vont dans WINPE_DRIVERS_PATH/net/<nom>/ et
# wimboot les livre au prochain démarrage PXE (cf. _winpe_driver_initrd_lines).
# Jusqu'ici, on ne pouvait les y déposer qu'en SSH.
_EXT_PILOTE_WINPE = (".inf", ".sys", ".cat", ".dll", ".bin")
_NOM_PILOTE_WINPE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _dossier_pilotes_winpe() -> Path:
    return Path(WINPE_DRIVERS_PATH) / "net"


@app.get("/winpe-pilotes")
def lister_pilotes_winpe(current_user: User = Depends(require_admin)):
    d = _dossier_pilotes_winpe()
    if not d.is_dir():
        return []
    out = []
    for p in sorted(x for x in d.iterdir() if x.is_dir()):
        fichiers = sorted(f.name for f in p.iterdir() if f.is_file())
        out.append({"nom": p.name, "fichiers": fichiers, "taille": sum((p / f).stat().st_size for f in fichiers)})
    return out


@app.post("/winpe-pilotes", status_code=201)
async def ajouter_pilote_winpe(fichiers: list[UploadFile], nom: str = Form(""), current_user: User = Depends(require_admin)):
    """Un .zip (ex. le pilote réseau extrait du site du constructeur) ou les
    fichiers .inf/.sys/.cat eux-mêmes. Seuls ces types sont gardés, à plat : WinPE
    les reçoit tous côte à côte dans System32."""
    contenu: dict[str, bytes] = {}
    for f in fichiers:
        brut = await f.read()
        nom_f = Path(f.filename or "").name
        if nom_f.lower().endswith(".zip"):
            try:
                z = zipfile.ZipFile(io.BytesIO(brut))
            except zipfile.BadZipFile:
                raise HTTPException(status_code=422, detail=f"{nom_f} n'est pas une archive .zip lisible")
            for n in z.namelist():
                base = Path(n).name
                if base.lower().endswith(_EXT_PILOTE_WINPE):
                    contenu[base] = z.read(n)
            nom = nom or Path(nom_f).stem
        elif nom_f.lower().endswith(_EXT_PILOTE_WINPE):
            contenu[nom_f] = brut
    if not any(n.lower().endswith(".inf") for n in contenu):
        raise HTTPException(status_code=422, detail=(
            "Aucun fichier .inf : un pilote réseau pour WinPE, c'est au moins un .inf et son .sys "
            "(souvent avec un .cat). Envoyez le .zip du pilote, ou ces fichiers."))
    if not any(n.lower().endswith(".sys") for n in contenu):
        raise HTTPException(status_code=422, detail="Aucun fichier .sys avec le .inf : le pilote serait inutilisable")
    nom = re.sub(r"[^A-Za-z0-9._-]+", "_", nom or Path(next(n for n in contenu if n.lower().endswith(".inf"))).stem).strip("._")
    if not _NOM_PILOTE_WINPE.match(nom or ""):
        raise HTTPException(status_code=422, detail="Nom de pilote invalide")
    racine = _dossier_pilotes_winpe()
    cible = racine / nom
    if cible.exists():
        raise HTTPException(status_code=409, detail=f"Un pilote « {nom} » existe déjà : supprimez-le d'abord")
    # System32 est plat : un fichier homonyme d'un autre pilote serait ignoré en silence.
    deja = {f.name.lower(): p.name for p in (racine.iterdir() if racine.is_dir() else []) if p.is_dir() for f in p.iterdir()}
    conflits = sorted(f"{n} (déjà dans « {deja[n.lower()]} »)" for n in contenu if n.lower() in deja)
    if conflits:
        raise HTTPException(status_code=409, detail="Fichiers de même nom qu'un pilote déjà présent : " + ", ".join(conflits))
    cible.mkdir(parents=True)
    for n, data in contenu.items():
        (cible / n).write_bytes(data)
    with Session(engine) as session:
        _log(session, current_user, "add_winpe_driver", details={"nom": nom, "fichiers": sorted(contenu)})
        session.commit()
    return {"nom": nom, "fichiers": sorted(contenu)}


@app.delete("/winpe-pilotes/{nom}", status_code=204)
def supprimer_pilote_winpe(nom: str, current_user: User = Depends(require_admin)):
    if not _NOM_PILOTE_WINPE.match(nom):
        raise HTTPException(status_code=404, detail="Pilote introuvable")
    cible = _dossier_pilotes_winpe() / nom
    if not cible.is_dir():
        raise HTTPException(status_code=404, detail="Pilote introuvable")
    shutil.rmtree(cible)
    with Session(engine) as session:
        _log(session, current_user, "delete_winpe_driver", details={"nom": nom})
        session.commit()


@app.get("/vpn-tunnels/disponibilite")
def vpn_disponibilite(current_user: User = Depends(require_admin)):
    """Les tunnels demandent OpenVPN et trois scripts root, posés à la main sur le
    serveur d'origine et par aucune installation : sans eux, l'onglet laissait
    créer un tunnel qui échouait à l'ouverture."""
    requis = {"OpenVPN": "/usr/sbin/openvpn", "osiris-vpn-apply.sh": vpn.VPN_APPLY_SCRIPT,
              "osiris-vpn-disable.sh": vpn.VPN_DISABLE_SCRIPT, "osiris-vpn-session.sh": vpn.VPN_SESSION_SCRIPT}
    manque = [nom for nom, chemin in requis.items() if not os.path.exists(chemin)]
    return {"installe": not manque, "manque": manque}


@app.get("/vpn-tunnels", dependencies=[Depends(get_current_user)])
def get_vpn_tunnels(org_id: Optional[int] = None):
    with Session(engine) as session:
        query = select(VpnTunnel)
        if org_id is not None:
            query = query.where(VpnTunnel.organization_id == org_id)
        return [_serialize_vpn_tunnel(t) for t in session.exec(query).all()]

def _clean_vpn_network_fields(route_cidr: Optional[str], remote_dns: Optional[str]) -> tuple:
    """Normalise et valide les champs réseau d'un tunnel.

    Une simple espace collée en fin de champ (copier-coller depuis une doc) faisait
    échouer ipaddress.ip_network() au moment de l'Apply, très loin de la saisie et
    avec un message incompréhensible. On nettoie et on valide ici, à la source.
    """
    if route_cidr is not None:
        route_cidr = route_cidr.strip()
        if route_cidr:
            try:
                ipaddress.ip_network(route_cidr, strict=False)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail=f"Réseau distant invalide : {route_cidr!r}. Format attendu : 192.168.10.0/24",
                )
    if remote_dns is not None:
        ips = [ip.strip() for ip in remote_dns.split(",") if ip.strip()]
        for ip in ips:
            try:
                ipaddress.ip_address(ip)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail=f"DNS distant invalide : {ip!r}. Format attendu : 192.168.10.5,192.168.10.6",
                )
        remote_dns = ",".join(ips)
    return route_cidr, remote_dns


@app.post("/vpn-tunnels", status_code=201)
def create_vpn_tunnel(data: VpnTunnelCreate, current_user: User = Depends(require_admin)):
    data.route_cidr, data.remote_dns = _clean_vpn_network_fields(data.route_cidr, data.remote_dns)
    with Session(engine) as session:
        org = session.get(Organization, data.organization_id)
        if not org:
            raise HTTPException(status_code=404, detail="Organisation introuvable")
        if session.exec(select(VpnTunnel).where(VpnTunnel.organization_id == data.organization_id)).first():
            raise HTTPException(status_code=400, detail="Cette organisation a déjà un tunnel VPN")
        try:
            slug = vpn.make_slug(org.slug)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        tunnel = VpnTunnel(
            organization_id=data.organization_id, name=data.name, slug=slug,
            ovpn_config=encrypt(data.ovpn_config) if data.ovpn_config else "",
            remote_dns=data.remote_dns, route_cidr=data.route_cidr,
            vpn_username=data.vpn_username,
            vpn_password=encrypt(data.vpn_password) if data.vpn_password else "",
            requires_totp=data.requires_totp, enabled=data.enabled,
        )
        session.add(tunnel)
        _log(session, current_user, "create_vpn_tunnel", details={"organization_id": data.organization_id, "name": data.name})
        session.commit()
        session.refresh(tunnel)
        return _serialize_vpn_tunnel(tunnel)

@app.patch("/vpn-tunnels/{tunnel_id}")
def update_vpn_tunnel(tunnel_id: int, data: VpnTunnelPatch, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        tunnel = session.get(VpnTunnel, tunnel_id)
        if not tunnel:
            raise HTTPException(status_code=404, detail="Tunnel introuvable")
        if data.name is not None: tunnel.name = data.name
        if data.ovpn_config is not None and data.ovpn_config != "":
            tunnel.ovpn_config = encrypt(data.ovpn_config)
        route_cidr, remote_dns = _clean_vpn_network_fields(data.route_cidr, data.remote_dns)
        if remote_dns is not None: tunnel.remote_dns = remote_dns
        if route_cidr is not None: tunnel.route_cidr = route_cidr
        if data.vpn_username is not None: tunnel.vpn_username = data.vpn_username
        if data.vpn_password is not None and data.vpn_password != "":
            tunnel.vpn_password = encrypt(data.vpn_password)
        if data.requires_totp is not None: tunnel.requires_totp = data.requires_totp
        if data.enabled is not None: tunnel.enabled = data.enabled
        session.add(tunnel)
        session.commit()
        return {"detail": "ok"}

@app.delete("/vpn-tunnels/{tunnel_id}", status_code=204)
def delete_vpn_tunnel(tunnel_id: int, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        tunnel = session.get(VpnTunnel, tunnel_id)
        if not tunnel:
            raise HTTPException(status_code=404, detail="Tunnel introuvable")
        try:
            vpn.disable_tunnel(session, tunnel)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=502, detail=f"Impossible de désactiver proprement le tunnel : {e}")
        _log(session, current_user, "delete_vpn_tunnel", details={"organization_id": tunnel.organization_id, "name": tunnel.name})
        session.delete(tunnel)
        session.commit()

@app.post("/vpn-tunnels/{tunnel_id}/apply")
def apply_vpn_tunnel(tunnel_id: int, body: VpnTunnelApply = VpnTunnelApply(), current_user: User = Depends(require_admin)):
    if body.totp_code is not None and not re.fullmatch(r"\d{4,8}", body.totp_code):
        raise HTTPException(status_code=400, detail="Code TOTP invalide")
    if body.duree_heures not in VPN_DUREES_HEURES:
        raise HTTPException(status_code=400, detail=(
            f"Durée d'ouverture invalide : {body.duree_heures} h. "
            f"Choix possibles : {', '.join(str(h) for h in VPN_DUREES_HEURES)} h."))
    duree = timedelta(hours=body.duree_heures)
    with Session(engine) as session:
        tunnel = session.get(VpnTunnel, tunnel_id)
        if not tunnel:
            raise HTTPException(status_code=404, detail="Tunnel introuvable")
        if not tunnel.ovpn_config:
            raise HTTPException(status_code=400, detail="Aucune configuration .ovpn enregistrée pour ce tunnel")
        try:
            vpn.apply_tunnel(session, tunnel, totp_code=body.totp_code, duree=duree)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except RuntimeError as e:
            tunnel.status = "failed"
            session.add(tunnel)
            session.commit()
            raise HTTPException(status_code=502, detail=str(e))
        connexion = vpn.attendre_connexion(tunnel.slug, tunnel.route_cidr)
        if connexion == "refuse":
            # Arrêté de lui-même : on désarme aussi la minuterie d'échéance.
            try:
                vpn.close_tunnel(tunnel.slug)
            except (RuntimeError, ValueError):
                pass
            tunnel.status = "failed"
            tunnel.closed_at = datetime.now(timezone.utc)
            tunnel.close_reason = "refuse"
            session.add(tunnel)
            _log(session, current_user, "apply_vpn_tunnel_refuse", details={
                "organization_id": tunnel.organization_id, "name": tunnel.name})
            session.commit()
            indice = ("le code TOTP était faux ou déjà périmé (il change toutes les 30 s), "
                      "ou le mot de passe du compte n'est plus bon" if tunnel.requires_totp
                      else "le mot de passe du compte n'est plus bon (expiré ? changé ?)")
            raise HTTPException(status_code=502, detail=(
                f"Le pare-feu du client a refusé la connexion du compte « {tunnel.vpn_username} » : "
                f"{indice}. Tunnel refermé aussitôt, pour ne pas verrouiller le compte à force "
                f"d'essais. À faire : réessayer avec un code tout frais ; si ça refuse encore, "
                f"vérifier le mot de passe du compte (fiche du tunnel)."))
        maintenant = datetime.now(timezone.utc)
        tunnel.status = vpn.tunnel_status(tunnel.slug)
        tunnel.last_applied_at = maintenant
        tunnel.expires_at = maintenant + duree
        tunnel.closed_at = None
        tunnel.close_reason = ""
        session.add(tunnel)
        _log(session, current_user, "apply_vpn_tunnel", details={
            "organization_id": tunnel.organization_id, "name": tunnel.name, "duree_heures": body.duree_heures})
        session.commit()
        return {**_serialize_vpn_tunnel(tunnel), "connexion": connexion}

@app.post("/vpn-tunnels/{tunnel_id}/close")
def close_vpn_tunnel(tunnel_id: int, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        tunnel = session.get(VpnTunnel, tunnel_id)
        if not tunnel:
            raise HTTPException(status_code=404, detail="Tunnel introuvable")
        try:
            vpn.close_tunnel(tunnel.slug)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=502, detail=str(e))
        tunnel.status = vpn.tunnel_status(tunnel.slug)
        tunnel.closed_at = datetime.now(timezone.utc)
        tunnel.close_reason = "manuel"
        session.add(tunnel)
        _log(session, current_user, "close_vpn_tunnel", details={"organization_id": tunnel.organization_id, "name": tunnel.name})
        session.commit()
        return _serialize_vpn_tunnel(tunnel)

@app.post("/vpn-tunnels/{tunnel_id}/extend")
def extend_vpn_tunnel(tunnel_id: int, body: VpnTunnelExtend, current_user: User = Depends(require_admin)):
    """Repousse l'échéance d'une session ouverte — sans la couper, donc sans TOTP."""
    if not 1 <= body.heures <= 4:
        raise HTTPException(status_code=400, detail="Prolongation possible de 1 à 4 heures à la fois")
    with Session(engine) as session:
        tunnel = session.get(VpnTunnel, tunnel_id)
        if not tunnel:
            raise HTTPException(status_code=404, detail="Tunnel introuvable")
        if vpn.tunnel_status(tunnel.slug) != "active":
            raise HTTPException(status_code=409, detail=(
                "Le tunnel est fermé : il n'y a rien à prolonger. L'ouvrir à nouveau."))
        maintenant = datetime.now(timezone.utc)
        depart = max(maintenant, vpn._utc(tunnel.expires_at) or maintenant)
        echeance = min(depart + timedelta(hours=body.heures), maintenant + vpn.DUREE_MAX)
        try:
            vpn.rearm_expiry(tunnel.slug, echeance - maintenant)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=502, detail=str(e))
        tunnel.expires_at = echeance
        session.add(tunnel)
        _log(session, current_user, "extend_vpn_tunnel", details={
            "organization_id": tunnel.organization_id, "name": tunnel.name, "heures": body.heures})
        session.commit()
        return _serialize_vpn_tunnel(tunnel)


def _activite_de_deploiement(session: Session, organization_id: int) -> tuple:
    """(dernière ligne de journal d'une machine de l'organisation, une machine
    vient-elle de démarrer un déploiement sans avoir encore rien écrit ?)"""
    machines = session.exec(select(Machine).where(Machine.organization_id == organization_id)).all()
    if not machines:
        return None, False
    derniere = session.exec(
        select(func.max(DeployLogLine.timestamp))
        .where(DeployLogLine.mac.in_([m.mac for m in machines]))
    ).one()
    en_attente = False
    for m in machines:
        if m.status != "deploying":
            continue
        a_ecrit = session.exec(
            select(func.count()).select_from(DeployLogLine)
            .where(DeployLogLine.mac == m.mac, DeployLogLine.run == m.deploy_log_run)
        ).one()
        if not a_ecrit:
            en_attente = True
            break
    return derniere, en_attente


def _tour_tunnels_vpn() -> None:
    """Une passe de surveillance : referme ce qui doit l'être, constate ce qui
    s'est fermé sans OSIRIS (minuterie d'échéance, plantage, arrêt à la main)."""
    log = logging.getLogger("osiris.vpn")
    with Session(engine) as session:
        for tunnel in session.exec(select(VpnTunnel)).all():
            etat = vpn.tunnel_status(tunnel.slug)
            maintenant = datetime.now(timezone.utc)
            if etat == "active":
                if tunnel.expires_at is None:
                    # Ouvert avant les sessions limitées, ou à la main : on lui donne
                    # l'échéance par défaut plutôt que de le laisser sans fin.
                    tunnel.expires_at = maintenant + vpn.DUREE_PAR_DEFAUT
                    try:
                        vpn.rearm_expiry(tunnel.slug, vpn.DUREE_PAR_DEFAUT)
                    except (RuntimeError, ValueError) as e:
                        log.warning("Tunnel %s : échéance non armée (%s)", tunnel.slug, e)
                derniere, en_attente = _activite_de_deploiement(session, tunnel.organization_id)
                raison = vpn.raison_de_fermer(
                    maintenant, tunnel.last_applied_at, tunnel.expires_at,
                    derniere, en_attente, vpn.delai_inactivite())
                if raison:
                    try:
                        vpn.close_tunnel(tunnel.slug)
                    except (RuntimeError, ValueError) as e:
                        log.error("Tunnel %s : fermeture automatique impossible (%s)", tunnel.slug, e)
                        continue
                    etat = vpn.tunnel_status(tunnel.slug)
                    tunnel.closed_at = maintenant
                    tunnel.close_reason = raison
                    _log_systeme(session, "vpn_ferme_auto", details={
                        "organization_id": tunnel.organization_id, "name": tunnel.name, "raison": raison})
            elif tunnel.status == "active" and tunnel.closed_at is None:
                # On le croyait ouvert et il ne l'est plus, sans qu'OSIRIS l'ait fermé.
                echeance = vpn._utc(tunnel.expires_at)
                raison = ("expiree" if echeance and maintenant >= echeance - timedelta(minutes=2)
                          else "hors_osiris")
                tunnel.closed_at = maintenant
                tunnel.close_reason = raison
                _log_systeme(session, "vpn_ferme_auto", details={
                    "organization_id": tunnel.organization_id, "name": tunnel.name, "raison": raison})
            tunnel.status = etat
            session.add(tunnel)
        session.commit()


async def _surveiller_tunnels_vpn() -> None:
    # Coupée par les tests : TestClient exécute le lifespan, et cette boucle pilote
    # les VRAIS tunnels de la machine (sudo) d'après la base qu'elle a sous la main.
    if os.environ.get("OSIRIS_VPN_SURVEILLANCE", "1") == "0":
        return
    while True:
        try:
            await run_in_threadpool(_tour_tunnels_vpn)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger("osiris.vpn").exception("Surveillance des tunnels VPN en échec")
        await asyncio.sleep(60)

@app.get("/vpn-tunnels/{tunnel_id}/status")
def get_vpn_tunnel_status(tunnel_id: int, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        tunnel = session.get(VpnTunnel, tunnel_id)
        if not tunnel:
            raise HTTPException(status_code=404, detail="Tunnel introuvable")
        tunnel.status = vpn.tunnel_status(tunnel.slug)
        session.add(tunnel)
        session.commit()
        return {"status": tunnel.status}


# ── Sites distants (cache de site) ────────────────────────────────────────────
# Le cache d'un site recopie chaque nuit images, WinPE et pilotes, puis rend compte
# ici. Le jeton, propre au site, est montré UNE fois à la création : OSIRIS n'en
# garde que l'empreinte, comme pour les machines (cf. jetons.py).

ENTETE_JETON_SITE = "X-Osiris-Site-Jeton"


class SiteCreate(SQLModel):
    nom: str


class RapportImage(SQLModel):
    nom: str
    taille: int
    mtime: int


class RapportCopie(SQLModel):
    ok: bool
    erreur: str = ""
    inachevee: bool = False     # coupée par la fin de la fenêtre de nuit
    duree_s: int = 0
    octets_recus: int = 0
    images: list[RapportImage] = []


def _serialize_site(s: Site) -> dict:
    return {
        "id": s.id, "nom": s.nom, "cree_le": s.cree_le, "rapport_le": s.rapport_le,
        "copie_reussie_le": s.copie_reussie_le, "erreur": s.erreur, "duree_s": s.duree_s,
        "octets_recus": s.octets_recus,
        "etat": sites.etat(s, sites.images_presentes(WIN_SHARE_PATH)),
    }


@app.get("/sites", dependencies=[Depends(get_current_user)])
def list_sites():
    with Session(engine) as session:
        return [_serialize_site(s) for s in session.exec(select(Site).order_by(Site.nom)).all()]


@app.post("/sites", status_code=201)
def create_site(data: SiteCreate, current_user: User = Depends(require_admin)):
    nom = data.nom.strip()
    if not nom:
        raise HTTPException(status_code=400, detail="Le nom du site est obligatoire")
    with Session(engine) as session:
        if session.exec(select(Site).where(Site.nom == nom)).first():
            raise HTTPException(status_code=400, detail=f"Le site « {nom} » existe déjà")
        jeton, empreinte = jetons.nouveau()
        site = Site(nom=nom, jeton_empreinte=empreinte)
        session.add(site)
        _log(session, current_user, "create_site", details={"nom": nom})
        session.commit()
        session.refresh(site)
        # Seule occasion de voir le jeton : il part dans la conf du cache.
        return {**_serialize_site(site), "jeton": jeton}


@app.post("/sites/{site_id}/jeton")
def renew_site_token(site_id: int, current_user: User = Depends(require_admin)):
    """Nouveau jeton : l'ancien cesse aussitôt de valoir (cache perdu, conf divulguée)."""
    with Session(engine) as session:
        site = session.get(Site, site_id)
        if not site:
            raise HTTPException(status_code=404, detail="Site introuvable")
        jeton, site.jeton_empreinte = jetons.nouveau()
        session.add(site)
        _log(session, current_user, "renew_site_token", details={"nom": site.nom})
        session.commit()
        return {"jeton": jeton}


@app.delete("/sites/{site_id}", status_code=204)
def delete_site(site_id: int, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        site = session.get(Site, site_id)
        if not site:
            raise HTTPException(status_code=404, detail="Site introuvable")
        _log(session, current_user, "delete_site", details={"nom": site.nom})
        session.delete(site)
        session.commit()


def _site_du_jeton(session: Session, jeton: Optional[str]) -> Site:
    if not jeton:
        raise HTTPException(status_code=401, detail="Jeton de site manquant")
    site = session.exec(select(Site).where(Site.jeton_empreinte == jetons.empreinte(jeton))).first()
    if not site or not site.jeton_empreinte:
        raise HTTPException(status_code=403, detail="Jeton de site inconnu")
    return site


@app.get("/sites/rapport")
@limiter.limit("30/minute")
def check_site_token(request: Request, jeton: Optional[str] = Header(None, alias=ENTETE_JETON_SITE)):
    """Le cache vérifie son jeton sans rien enregistrer (installer-cache.sh verifier).

    Sans ce contrôle, un jeton renouvelé dans OSIRIS mais pas sur le cache ne se
    voyait qu'à la copie suivante, par un onglet Sites figé.
    """
    with Session(engine) as session:
        return {"site": _site_du_jeton(session, jeton).nom}


@app.post("/sites/rapport")
@limiter.limit("30/minute")
def report_site_copy(request: Request, data: RapportCopie,
                     jeton: Optional[str] = Header(None, alias=ENTETE_JETON_SITE)):
    """Compte rendu d'une copie de nuit, envoyé par le cache lui-même.

    Le jeton seul identifie le site : un nom dans l'URL se devinerait, et un
    faux compte rendu « tout va bien » masquerait un cache en retard.
    """
    with Session(engine) as session:
        site = _site_du_jeton(session, jeton)
        maintenant = datetime.now(timezone.utc)
        site.rapport_le = maintenant
        site.duree_s = max(0, data.duree_s)
        site.octets_recus = max(0, data.octets_recus)
        site.inachevee = bool(data.inachevee and not data.ok)
        if data.ok:
            site.erreur = ""
            site.copie_reussie_le = maintenant
            site.images = json.dumps([i.model_dump() for i in data.images[:200]])
        else:
            # Une copie ratée ne dit rien de fiable sur ce que le cache possède :
            # on garde la liste de la dernière réussite.
            site.erreur = (data.erreur.strip() or "erreur non précisée")[:500]
        session.add(site)
        session.commit()
        return {"etat": sites.etat(site, sites.images_presentes(WIN_SHARE_PATH))["code"]}


# ── Utilisateurs ───────────────────────────────────────────────────────────────

@app.get("/users", dependencies=[Depends(require_admin)])
def get_users():
    with Session(engine) as session:
        users = session.exec(select(User)).all()
        return [{"id": u.id, "email": u.email, "role": u.role} for u in users]


@app.post("/users", status_code=201)
def create_user(body: UserCreate, current_user: User = Depends(require_admin)):
    if body.role not in ("admin", "technician"):
        raise HTTPException(status_code=400, detail="Rôle invalide : admin ou technician")
    valider_force_mot_de_passe(body.password, body.email)
    with Session(engine) as session:
        if session.exec(select(User).where(User.email == body.email)).first():
            raise HTTPException(status_code=400, detail="Cet email est déjà utilisé")
        new_user = User(email=body.email, hashed_password=hash_password(body.password), role=body.role)
        session.add(new_user)
        _log(session, current_user, "create_user", details={"email": body.email, "role": body.role})
        session.commit()
        session.refresh(new_user)
        return {"id": new_user.id, "email": new_user.email, "role": new_user.role}


@app.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: int, current_user: User = Depends(require_admin)):
    if current_user.id == user_id:
        raise HTTPException(status_code=400, detail="Vous ne pouvez pas supprimer votre propre compte")
    with Session(engine) as session:
        user = session.get(User, user_id)
        if not user:
            raise HTTPException(status_code=404, detail="Utilisateur introuvable")
        _log(session, current_user, "delete_user", details={"email": user.email})
        session.delete(user)
        session.commit()


# ── 2FA TOTP ───────────────────────────────────────────────────────────────────

APP_NAME = "OSIRIS"

@app.get("/auth/totp/setup")
def totp_setup(current_user: User = Depends(get_current_user)):
    """Genere un nouveau secret TOTP et retourne le QR code en base64. Ne sauvegarde pas encore."""
    secret = pyotp.random_base32()
    uri = pyotp.totp.TOTP(secret).provisioning_uri(name=current_user.email, issuer_name=APP_NAME)
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    qr_b64 = base64.b64encode(buf.getvalue()).decode()
    return {"secret": secret, "qr_png_b64": qr_b64, "uri": uri}


class TotpEnableRequest(SQLModel):
    secret: str   # le secret genere par /setup
    code: str     # code 6 chiffres a verifier avant de sauvegarder

@app.post("/auth/totp/enable")
def totp_enable(data: TotpEnableRequest, current_user: User = Depends(get_current_user)):
    """Confirme le secret TOTP avec un code valide et l'active sur le compte."""
    totp = pyotp.TOTP(data.secret)
    if not totp.verify(data.code, valid_window=1):
        raise HTTPException(status_code=400, detail="Code invalide ou expire")
    with Session(engine) as session:
        user = session.get(User, current_user.id)
        user.totp_secret = encrypt(data.secret)
        session.add(user)
        _log(session, current_user, "totp_enable")
        session.commit()
    return {"detail": "Double authentification activee"}


class TotpDisableRequest(SQLModel):
    password: str

@app.post("/auth/totp/disable")
def totp_disable(data: TotpDisableRequest, current_user: User = Depends(get_current_user)):
    """Desactive le 2FA apres verification du mot de passe courant."""
    if not verify_password(data.password, current_user.hashed_password):
        raise HTTPException(status_code=400, detail="Mot de passe incorrect")
    with Session(engine) as session:
        user = session.get(User, current_user.id)
        user.totp_secret = ""
        session.add(user)
        _log(session, current_user, "totp_disable")
        session.commit()
    return {"detail": "Double authentification desactivee"}


@app.get("/auth/totp/status")
def totp_status(current_user: User = Depends(get_current_user)):
    return {"totp_enabled": bool(current_user.totp_secret)}


class TotpVerifyRequest(SQLModel):
    temp_token: str
    code: str

@app.post("/auth/totp/verify")
@limiter.limit("10/minute")
def totp_verify(request: Request, data: TotpVerifyRequest):
    """Deuxieme etape du login : verifie le code TOTP et retourne le vrai JWT."""
    from auth import decode_temp_token
    payload = decode_temp_token(data.temp_token)
    if not payload:
        raise HTTPException(status_code=401, detail="Token temporaire invalide ou expire")
    user_id = payload.get("sub")
    with Session(engine) as session:
        user = session.exec(select(User).where(User.id == int(user_id))).first()
        if not user or not user.totp_secret:
            raise HTTPException(status_code=401, detail="Utilisateur introuvable ou 2FA non configure")
        totp = pyotp.TOTP(decrypt(user.totp_secret))
        if not totp.verify(data.code, valid_window=1):
            raise HTTPException(status_code=400, detail="Code incorrect")
        token = create_token({"sub": str(user.id), "role": user.role, "email": user.email})
        return {"access_token": token, "token_type": "bearer"}


# ── Cles API personnelles ──────────────────────────────────────────────────────

@app.get("/auth/api-keys")
def list_api_keys(current_user: User = Depends(get_current_user)):
    """Liste les cles API de l'utilisateur connecte (jamais la cle en clair)."""
    with Session(engine) as session:
        keys = session.exec(select(ApiKey).where(ApiKey.user_id == current_user.id)).all()
        return [
            {
                "id": k.id,
                "name": k.name,
                "prefix": k.prefix,
                "created_at": k.created_at.isoformat(),
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            }
            for k in keys
        ]


class ApiKeyCreate(SQLModel):
    name: str

@app.post("/auth/api-keys", status_code=201)
def create_api_key(data: ApiKeyCreate, current_user: User = Depends(get_current_user)):
    """Genere une nouvelle cle API. La cle est retournee en clair UNE SEULE FOIS."""
    if not data.name.strip():
        raise HTTPException(status_code=400, detail="Le nom de la cle est requis")
    raw_key = "osiris_sk_" + secrets.token_hex(24)   # osiris_sk_ + 48 chars hex = 58 chars total
    prefix = raw_key[:16]                              # "osiris_sk_" + 6 chars
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    with Session(engine) as session:
        api_key = ApiKey(
            user_id=current_user.id,
            name=data.name.strip(),
            prefix=prefix,
            key_hash=key_hash,
        )
        session.add(api_key)
        _log(session, current_user, "create_api_key", details={"name": data.name})
        session.commit()
        session.refresh(api_key)
        return {
            "id": api_key.id,
            "name": api_key.name,
            "prefix": api_key.prefix,
            "key": raw_key,   # retourne en clair UNE SEULE FOIS
            "created_at": api_key.created_at.isoformat(),
        }


@app.delete("/auth/api-keys/{key_id}", status_code=204)
def revoke_api_key(key_id: int, current_user: User = Depends(get_current_user)):
    """Revoque une cle API. Seul le proprietaire peut la supprimer."""
    with Session(engine) as session:
        api_key = session.get(ApiKey, key_id)
        if not api_key:
            raise HTTPException(status_code=404, detail="Cle introuvable")
        if api_key.user_id != current_user.id and current_user.role != "admin":
            raise HTTPException(status_code=403, detail="Acces refuse")
        _log(session, current_user, "revoke_api_key", details={"name": api_key.name})
        session.delete(api_key)
        session.commit()


# ── Profils de déploiement ─────────────────────────────────────────────────────

def _profile_summary(p: Profile, session: Session | None = None) -> dict:
    """Ce que le profil fera VRAIMENT à une machine, en quelques lignes lisibles.

    Deux profils Debian identiques à l'œil, dont un seul donnait un accès : le
    second a déployé une machine où personne ne pouvait entrer, et OSIRIS l'a
    déclarée réussie. Rien, dans la liste, ne distinguait les deux. Ce résumé
    se lit sur les MÊMES conditions que les scripts de premier démarrage — s'il
    les paraphrasait, il finirait par annoncer ce que la machine ne fait pas.

    Chaque ligne : {"sujet", "texte", "ton"} avec ton ∈ ok | attention | neutre.
    `alerte` est non vide quand le profil ne laisse AUCUN moyen d'entrer dans
    une VM. Une machine physique n'est pas concernée : son installeur pose un
    mot de passe aléatoire, affiché une fois à la création de la fiche. Une VM
    n'en reçoit aucun — c'est pour elle que l'alerte vaut refus.
    """
    serveur = p.machine_type == "server"
    domaine, join_user, join_password = _resolve_domain(p, session)
    lignes: list[dict] = []

    def ligne(sujet: str, texte: str, ton: str = "neutre"):
        lignes.append({"sujet": sujet, "texte": texte, "ton": ton})

    ligne("Type", "Serveur" if serveur else "Poste de travail")

    # Mêmes conditions que firstboot-ubuntu.sh.j2 / unattend.xml.j2
    if p.os == "windows":
        jonction = bool(p.join_domain and join_user and join_password)
    else:
        jonction = bool(p.join_domain and domaine and join_user and join_password)
    if jonction:
        ligne("Domaine", f"joint {domaine}", "ok")
    elif p.join_domain and p.os == "windows":
        ligne("Domaine", f"{domaine} sans compte de jonction : n'aboutit que si "
                         "le compte ordinateur existe déjà dans l'AD", "attention")
    elif p.join_domain:
        ligne("Domaine", "jonction demandée mais aucun compte de jonction : "
                         "la machine restera hors domaine", "attention")
    else:
        ligne("Domaine", "hors domaine")

    if p.os == "windows":
        rotation = (f", renouvelé tous les {p.laps_rotation_days} j"
                    if p.laps_rotation_days else "")
        ligne("Accès", f"administrateur local, mot de passe unique gardé par OSIRIS{rotation}", "ok")
        return {"lignes": lignes, "alerte": ""}

    cles = [c for c in (p.ssh_authorized_keys or "").splitlines()
            if c.strip() and not c.strip().startswith("#")]
    user = (p.default_user or "").strip()
    acces_ssh = bool(user and cles)
    if user:
        ligne("Compte", f"{user} (sudo)")
    if acces_ssh:
        ligne("SSH", f"par clé pour {user} ({len(cles)} clé{'s' if len(cles) > 1 else ''})", "ok")
    elif cles:
        ligne("SSH", "clés présentes mais aucun compte local : elles ne seront posées nulle part", "attention")
    else:
        ligne("SSH", "aucune clé", "attention")
    if serveur:
        # Durcissement serveur : le mot de passe ne compte plus en SSH, seulement en console
        ligne("Mot de passe SSH", "désactivé")
    if p.set_root_password:
        ligne("Secours", "mot de passe root en console, gardé par OSIRIS", "ok")
    else:
        ligne("Secours", "aucun accès console")

    alerte = ""
    if not (acces_ssh or jonction or p.set_root_password):
        alerte = ("Aucun accès prévu pour une VM : ni clé SSH, ni domaine, ni mot de passe "
                  "root de secours. Elle se déploierait et personne ne pourrait s'y connecter.")
    return {"lignes": lignes, "alerte": alerte}


def _profile_dict(p: Profile, session: Session | None = None) -> dict:
    return {
        "resume": _profile_summary(p, session),
        "id": p.id, "name": p.name, "os": p.os,
        "locale": p.locale, "keyboard": p.keyboard, "timezone": p.timezone,
        "default_user": p.default_user, "extra_packages": p.extra_packages,
        "join_domain": p.join_domain, "domain": p.domain,
        "domain_join_user": p.domain_join_user,
        "domain_join_password": "***" if p.domain_join_password else "",
        "win_image": p.win_image,
        "win_index": p.win_index,
        "enable_bitlocker": p.enable_bitlocker,
        "bitlocker_pin": p.bitlocker_pin,
        "network_drives": p.network_drives or "",
        "printers": p.printers or "",
        "post_script": p.post_script or "",
        "tv_suffix": "***" if p.tv_suffix else "",
        "app_ids": p.app_ids or "",
        "machine_type": p.machine_type or "workstation",
        "ssh_authorized_keys": p.ssh_authorized_keys or "",
        "ntp_servers": p.ntp_servers or "",
        "apt_mirror": p.apt_mirror or "",
        "apt_proxy": p.apt_proxy or "",
        "vm_vcpus": p.vm_vcpus,
        "vm_ram_mb": p.vm_ram_mb,
        "vm_disk_gb": p.vm_disk_gb,
        "vm_data_disk_gb": p.vm_data_disk_gb,
        "set_root_password": p.set_root_password,
        "laps_rotation_days": p.laps_rotation_days,
        "domain_config_id": p.domain_config_id,
        "withsecure_profile_id": p.withsecure_profile_id or "",
        "glpi_tag": p.glpi_tag or "",
    }


def _resolve_domain(p: Profile, session: Session | None) -> tuple[str, str, str]:
    """Domaine et compte de jonction EFFECTIFS du profil : (domaine, user, mot de passe clair).

    Partagé par le rendu des scripts et par le résumé affiché : si les deux
    résolvaient chacun de leur côté, l'écran pourrait annoncer une jonction que
    la machine ne fera pas.
    """
    # La DomainConfig liée fournit des valeurs, mais ne doit
    # écraser un champ du profil QUE si elle le renseigne réellement — sinon on efface
    # silencieusement le compte de jonction du profil (footgun : jonction avec creds vides).
    domain = p.domain
    domain_join_user = p.domain_join_user
    domain_join_password = decrypt(p.domain_join_password or "")
    if p.domain_config_id and session:
        dc = session.get(DomainConfig, p.domain_config_id)
        if dc:
            if dc.domain:
                domain = dc.domain
            # Le compte de jonction est un couple user+password : on ne prend celui de la
            # DomainConfig que si elle définit un utilisateur, sinon on conserve celui du profil
            # (évite de mélanger l'user de la DomainConfig avec le mot de passe du profil).
            if dc.join_user:
                domain_join_user = dc.join_user
                domain_join_password = decrypt(dc.join_password or "")
    return domain, domain_join_user, domain_join_password


def _profile_for_template(p: Profile, session: Session | None = None) -> dict:
    """Profil avec secrets déchiffrés — uniquement pour les templates Jinja2, jamais renvoyé au client."""
    domain, domain_join_user, domain_join_password = _resolve_domain(p, session)
    # WiFi : porte par la DomainConfig. On la retrouve via domain_config_id, sinon
    # (profil a domaine inline) via correspondance sur le nom de domaine resolu.
    wifi_ssid = ""
    wifi_password = ""
    linux_sudo_group = ""
    linux_docker_group = ""
    if session:
        dc_wifi = session.get(DomainConfig, p.domain_config_id) if p.domain_config_id else None
        if not dc_wifi and domain:
            dc_wifi = session.exec(select(DomainConfig).where(DomainConfig.domain == domain)).first()
        if dc_wifi:
            wifi_ssid = dc_wifi.wifi_ssid
            wifi_password = decrypt(dc_wifi.wifi_password or "")
            linux_sudo_group = dc_wifi.linux_sudo_group or ""
            linux_docker_group = dc_wifi.linux_docker_group or ""
    return {
        "locale": p.locale, "keyboard": p.keyboard, "timezone": p.timezone,
        "default_user": p.default_user, "extra_packages": p.extra_packages,
        "join_domain": p.join_domain, "domain": domain,
        "domain_join_user": domain_join_user,
        "domain_join_password": domain_join_password,
        "win_image": p.win_image or "",
        "win_index": p.win_index,
        "enable_bitlocker": p.enable_bitlocker,
        "bitlocker_pin": p.bitlocker_pin,
        "laps_rotation_days": p.laps_rotation_days,
        "network_drives": json.loads(p.network_drives) if p.network_drives else [],
        "printers": json.loads(p.printers) if p.printers else [],
        "post_script": p.post_script or "",
        "tv_suffix": decrypt(p.tv_suffix or ""),
        "app_ids": p.app_ids or "",
        "domain_config_id": p.domain_config_id,
        "wifi_ssid": wifi_ssid,
        "linux_sudo_group": linux_sudo_group,
        "linux_docker_group": linux_docker_group,
        "wifi_password": wifi_password,
        "machine_type": p.machine_type or "workstation",
        "ssh_authorized_keys": p.ssh_authorized_keys or "",
        "set_root_password": p.set_root_password,
        "vm_data_disk_gb": p.vm_data_disk_gb,
        # Temps et depots : appliques par cloud-init lui-meme (directives natives),
        # donc valables meme quand la machine ne joint pas OSIRIS. Les serveurs de
        # temps sont AUSSI ecrits par le premier demarrage (clone nu, sans
        # cloud-init) dans des fichiers de configuration : seul un nom ou une
        # adresse passe, jamais de quoi y glisser une directive.
        "ntp_servers": [x.strip() for x in (p.ntp_servers or "").split(",")
                        if _NTP_RE.fullmatch(x.strip())],
        "apt_mirror": (p.apt_mirror or "").strip(),
        "apt_proxy": (p.apt_proxy or "").strip(),
    }


_NTP_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.:-]{0,252})")


def _resolve_profile(session: Session, machine: Machine) -> Profile:
    """Retourne le profil de la machine, ou le premier profil par défaut pour son OS."""
    if machine.profile_id:
        profile = session.get(Profile, machine.profile_id)
        if profile:
            return profile
    # ORDER BY : sans lui, « le premier » est l'ordre physique de Postgres, qui
    # change à chaque mise à jour d'un profil. L'écran annonce le plus ancien.
    profile = session.exec(select(Profile).where(Profile.os == machine.os).order_by(Profile.id)).first()
    if profile:
        return profile
    return Profile(name="_fallback", os=machine.os)


def _refus_licences(session: Session, os_machine: str, profile: Profile,
                    org_id: Optional[int]) -> list[str]:
    """Applications à licence du profil qui ne peuvent pas s'installer pour cette
    organisation (pas de clé, ou clé écrite dans l'application). Voir licences.py."""
    if not (os_machine or "").startswith("windows"):
        return []   # WithSecure ne s'installe que par le premier démarrage Windows
    ids = [int(i) for i in (profile.app_ids or "").split(",") if i.strip().isdigit()]
    if not ids:
        return []
    org = session.get(Organization, org_id) if org_id else None
    cle = decrypt(org.withsecure_voucher) if org and org.withsecure_voucher else ""
    profil = profile.withsecure_profile_id or (org.withsecure_profile_id if org else "")
    apps = session.exec(select(Application).where(Application.id.in_(ids))).all()
    return [r for a in apps if (r := licences.refus(a, cle, profil, org.name if org else ""))]


def _exiger_licences(session: Session, os_machine: str, profile: Profile,
                     org_id: Optional[int]) -> None:
    """Refuse AVANT le déploiement plutôt que d'enregistrer un poste sur la licence
    d'un autre client — ou de le livrer sans antivirus en s'en apercevant après."""
    raisons = _refus_licences(session, os_machine, profile, org_id)
    if raisons:
        raise HTTPException(status_code=409, detail=(
            " ; ".join(raisons) + ". Renseigner la licence sur la fiche de l'organisation "
            "(Administration → Organisations), ou choisir un profil sans WithSecure."))


@app.get("/profiles", dependencies=[Depends(get_current_user)])
def get_profiles():
    with Session(engine) as session:
        # Combien de machines suivent chaque profil (tour UX A2) : compté ici, sur
        # TOUTES les machines, et non par l'écran, dont la liste peut être
        # filtrée sur un client.
        compte = dict(session.exec(
            select(Machine.profile_id, func.count()).group_by(Machine.profile_id)).all())
        return [{**_profile_dict(p, session), "nb_machines": compte.get(p.id, 0)}
                for p in session.exec(select(Profile).order_by(Profile.id)).all()]


def _appliquer_config_ad(session: Session, profile: Profile) -> None:
    """Aligne un profil sur la configuration AD à laquelle il est lié.

    Quand la fiche porte son propre compte de jonction, c'est lui qui sert
    (`_resolve_domain`) : celui du profil n'est plus qu'un secret dormant, que
    l'écran continuait d'afficher comme s'il comptait, et qui reprendrait du
    service le jour où l'on viderait le compte de la fiche. On le retire. Une
    fiche SANS compte laisse en revanche celui du profil en place : c'est le
    cas « domaine et Wi-Fi centralisés, compte propre au profil ».
    """
    if not profile.domain_config_id:
        profile.domain_config_id = None      # 0 = détacher le profil de sa fiche
        return
    dc = session.get(DomainConfig, profile.domain_config_id)
    if not dc:
        raise HTTPException(status_code=400, detail=(
            f"Configuration AD n°{profile.domain_config_id} introuvable."))
    if dc.domain:
        profile.domain = dc.domain
    if dc.join_user:
        profile.domain_join_user = ""
        profile.domain_join_password = ""


def _valider_profil_ws(brut: str) -> str:
    try:
        return licences.normaliser_profil(brut)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _valider_etiquette_glpi(brut: str) -> str:
    try:
        return normaliser_etiquette_glpi(brut)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _verifier_jonction(session: Session, profile: Profile) -> None:
    """Un profil qui demande la jonction sans de quoi la faire échouait au
    premier démarrage de chaque PC (case cochée d'office et domaine d'exemple
    « entreprise.local », constaté à la répétition du 09/12). Refusé ici."""
    if not profile.join_domain:
        return
    # Valeurs EFFECTIVES (fiche Domaine AD comprise), celles que verra la machine.
    domaine, compte, mot_de_passe = _resolve_domain(profile, session)
    manque = [nom for nom, v in (("le domaine", domaine), ("le compte de jonction", compte),
                                 ("le mot de passe de jonction", mot_de_passe)) if not (v or "").strip()]
    if manque:
        raise HTTPException(status_code=422, detail=(
            "Joindre le domaine : il manque " + ", ".join(manque) + ". Renseignez-les, choisissez une fiche "
            "Domaine AD, ou décochez « Joindre le domaine »."))


@app.post("/profiles", status_code=201)
def create_profile(body: ProfileCreate, current_user: User = Depends(require_admin)):
    if body.os not in ("ubuntu", "windows", "debian"):
        raise HTTPException(status_code=400, detail="OS invalide : ubuntu, debian ou windows")
    with Session(engine) as session:
        data = body.model_dump()
        data["withsecure_profile_id"] = _valider_profil_ws(data["withsecure_profile_id"])
        data["glpi_tag"] = _valider_etiquette_glpi(data["glpi_tag"])
        data["tv_suffix"] = encrypt(data.get("tv_suffix", ""))
        data["domain_join_password"] = encrypt(data.get("domain_join_password", ""))
        profile = Profile(**data)
        _appliquer_config_ad(session, profile)
        _verifier_jonction(session, profile)
        session.add(profile)
        _log(session, current_user, "create_profile", details={"name": body.name, "os": body.os})
        session.commit()
        session.refresh(profile)
        return _profile_dict(profile, session)


@app.patch("/profiles/{profile_id}")
def update_profile(profile_id: int, patch: ProfilePatch, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        profile = session.get(Profile, profile_id)
        if not profile:
            raise HTTPException(status_code=404, detail="Profil introuvable")
        changes = patch.model_dump(exclude_none=True)
        # Meme controle qu'a la creation : un OS fantaisiste ne casse rien tout
        # de suite, il fait rendre le mauvais gabarit de premier demarrage des
        # semaines plus tard, sur chaque machine du profil.
        if "os" in changes and changes["os"] not in ("ubuntu", "windows", "debian"):
            raise HTTPException(status_code=400, detail=(
                f"OS « {changes['os']} » inconnu — attendu : ubuntu, debian ou windows."))
        if "withsecure_profile_id" in changes:
            changes["withsecure_profile_id"] = _valider_profil_ws(changes["withsecure_profile_id"])
        if "glpi_tag" in changes:
            changes["glpi_tag"] = _valider_etiquette_glpi(changes["glpi_tag"])
        # `_profile_dict` masque ces deux secrets en « *** », et l'écran d'édition
        # renvoie le profil tel qu'il l'a lu : sans ce filtre, enregistrer un profil
        # sans toucher au mot de passe remplaçait le mot de passe de jonction par
        # trois étoiles. Rien ne le montrait — le champ paraît toujours rempli — et
        # la jonction échouait au déploiement suivant. Même piège, déjà corrigé,
        # que le secret des hyperviseurs. Le mot de passe vide vaut aussi
        # « inchangé » (c'est ce qu'annonce le formulaire) ; pour l'effacer, on
        # vide le compte : un mot de passe sans compte ne sert à rien.
        if changes.get("tv_suffix") == "***":
            changes.pop("tv_suffix")
        elif "tv_suffix" in changes:
            changes["tv_suffix"] = encrypt(changes["tv_suffix"])
        if changes.get("domain_join_password") in ("", "***"):
            changes.pop("domain_join_password")
        elif "domain_join_password" in changes:
            changes["domain_join_password"] = encrypt(changes["domain_join_password"])
        if changes.get("domain_join_user") == "":
            changes["domain_join_password"] = ""
        for field, value in changes.items():
            setattr(profile, field, value)
        _appliquer_config_ad(session, profile)
        _verifier_jonction(session, profile)
        session.add(profile)
        _log(session, current_user, "update_profile", details={"id": profile_id, **changes})
        session.commit()
        session.refresh(profile)
        return _profile_dict(profile, session)


@app.delete("/profiles/{profile_id}", status_code=204)
def delete_profile(profile_id: int, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        profile = session.get(Profile, profile_id)
        if not profile:
            raise HTTPException(status_code=404, detail="Profil introuvable")
        _log(session, current_user, "delete_profile", details={"name": profile.name})
        session.delete(profile)
        session.commit()


@app.post("/profiles/{profile_id}/clone", status_code=201)
def clone_profile(profile_id: int, current_user: User = Depends(require_admin)):
    """Duplique un profil existant : TOUS les champs sauf l'identifiant.

    Construit depuis le profil source plutôt qu'en recopiant les champs un à un.
    L'énumération manuelle disait déjà « tous les champs » et en avait perdu
    DOUZE au fil des ajouts — dont `ssh_authorized_keys`, c'est-à-dire l'accès à
    la machine. Dupliquer un profil qui marche donnait un profil qui déploie des
    machines où personne ne peut entrer, sans le moindre avertissement.

    Écrit ainsi, un champ ajouté au modèle demain suivra tout seul.
    """
    with Session(engine) as session:
        src = session.get(Profile, profile_id)
        if not src:
            raise HTTPException(status_code=404, detail="Profil introuvable")
        champs = {k: v for k, v in src.model_dump().items() if k != "id"}
        champs["name"] = f"{src.name} (copie)"
        clone = Profile(**champs)
        session.add(clone)
        _log(session, current_user, "clone_profile", details={"source": src.name})
        session.commit()
        session.refresh(clone)
        return _profile_dict(clone, session)


# ── Images OS ─────────────────────────────────────────────────────────────────

class ImageCreate(SQLModel):
    name: str
    version: str
    os: str = "ubuntu"
    iso_url: str
    wim_name: str = ""   # Windows : nom du .wim cible sur le partage (ex. "server2022.wim").
                         # Vide = install.wim. Permet de faire coexister client / Server.


# ── Applications (winget / apt) ───────────────────────────────────────────────

class ApplicationCreate(SQLModel):
    name: str
    winget_id: str = ""
    apt_package: str = ""
    category: str = "tools"
    icon: str = "📦"
    linux_post_install: str = ""
    linux_source: str = "apt"
    linux_repo: str = ""
    linux_repo_key: str = ""
    snap_classic: bool = False
    linux_user_script: str = ""
    # Installation Windows : winget, ou installeur dédié servi par OSIRIS (cf.
    # _valider_installeur_windows). Créables depuis l'écran depuis le 02/12 :
    # avant, une application MSI/EXE ne s'ajoutait qu'en base.
    install_type: str = "winget"
    installer_file: str = ""
    installer_config_file: str = ""
    install_args: str = ""
    detect_name: str = ""


class ApplicationPatch(SQLModel):
    name: Optional[str] = None
    winget_id: Optional[str] = None
    apt_package: Optional[str] = None
    category: Optional[str] = None
    icon: Optional[str] = None
    linux_post_install: Optional[str] = None
    linux_source: Optional[str] = None
    linux_repo: Optional[str] = None
    linux_repo_key: Optional[str] = None
    snap_classic: Optional[bool] = None
    linux_user_script: Optional[str] = None
    install_type: Optional[str] = None
    installer_file: Optional[str] = None
    installer_config_file: Optional[str] = None
    install_args: Optional[str] = None
    detect_name: Optional[str] = None


SOURCES_LINUX = ("apt", "depot", "deb", "snap", "utilisateur")
_NOMS_PAQUETS = re.compile(r"[a-z0-9][a-z0-9.+-]*( [a-z0-9][a-z0-9.+-]*)*")
_INTERDITS = r"\s'\"`$\\"          # rien qui sorte d'une chaine bash
_URL_HTTPS = re.compile(rf"https://[^{_INTERDITS}]+")
_LIGNE_DEPOT = re.compile(
    r"deb \[[^\]'\"`$\\\n]*\{cle\}[^\]'\"`$\\\n]*\] "
    rf"https://[^{_INTERDITS}]+( [^{_INTERDITS}]+)+")


def _valider_source_linux(a: Application) -> None:
    """Refuse une source Linux qui ne pourrait pas s'installer, ou qui glisserait
    autre chose qu'un nom ou une URL dans le script root du premier demarrage.

    Valide l'objet COMPLET (apres fusion d'un PATCH) : un changement de source
    sans le depot qui va avec serait sinon accepte, puis echouerait en silence
    sur chaque poste.
    """
    def refus(msg: str):
        raise HTTPException(status_code=422, detail=f"{a.name} : {msg}")
    src = a.linux_source or "apt"
    if src not in SOURCES_LINUX:
        refus(f"source Linux inconnue « {src} » ({', '.join(SOURCES_LINUX)})")
    paquets = (a.apt_package or "").strip()
    if paquets and not _NOMS_PAQUETS.fullmatch(paquets):
        refus("nom(s) de paquet Linux : minuscules, chiffres, . + - séparés par des espaces")
    if not paquets:
        return  # pas de version Linux : le reste est ignore
    depot, cle = (a.linux_repo or "").strip(), (a.linux_repo_key or "").strip()
    if src == "depot":
        if depot.startswith("ppa:"):
            if not re.fullmatch(r"ppa:[a-z0-9.+-]+/[a-z0-9.+-]+", depot):
                refus("PPA attendu sous la forme ppa:proprietaire/nom")
        else:
            if not _LIGNE_DEPOT.fullmatch(depot):
                refus("dépôt attendu : « deb [signed-by={cle}] https://... suite composant »")
            if not _URL_HTTPS.fullmatch(cle):
                refus("URL https de la clé du dépôt obligatoire")
    elif src == "deb":
        if not (_URL_HTTPS.fullmatch(depot) and depot.endswith(".deb")):
            refus("URL https du paquet .deb obligatoire")
    elif src == "snap":
        if " " in paquets:
            refus("un seul snap par application")
    elif src == "utilisateur":
        if not (a.linux_user_script or "").strip():
            refus("script de première connexion obligatoire")


INSTALLEURS_DIR = Path("static/installers")
# Fichiers servis aux machines : un nom simple, sans chemin, avec une extension
# attendue. Le nom finit dans l'URL de téléchargement et dans le script.
_NOM_INSTALLEUR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
EXTENSIONS_INSTALLEUR = (".msi", ".exe", ".xml", ".ini", ".cfg", ".json", ".zip", ".mst")
# Caractères qui sortiraient de la chaîne PowerShell où chaque champ est écrit :
# arguments entre apostrophes, noms entre guillemets. Le script tourne en
# administrateur sur chaque poste : une apostrophe dans les arguments cassait
# l'installation de TOUS les postes du profil, ou y exécutait autre chose.
_INTERDITS_ARGS = set("'\r\n\x00`")
_INTERDITS_NOM = set("'\"$`\r\n\x00")


def _nom_installeur_valide(nom: str) -> bool:
    return bool(_NOM_INSTALLEUR.match(nom)) and nom.lower().endswith(EXTENSIONS_INSTALLEUR) \
        and ".." not in nom


def _valider_installeur_windows(a: Application) -> None:
    """Refuse (422) une installation Windows qui ne pourrait pas marcher."""
    def refus(msg: str):
        raise HTTPException(status_code=422, detail=f"Installation Windows : {msg}")
    if a.install_type not in ("winget", "msi", "exe"):
        refus("type inconnu (winget, msi ou exe)")
    if a.install_type == "winget":
        return
    for nom, valeur in (("nom de l'application", a.name), ("nom de détection", a.detect_name)):
        if set(valeur or "") & _INTERDITS_NOM:
            refus(f"le {nom} ne peut contenir ni guillemet, ni apostrophe, ni $, ni `")
    if set(a.install_args or "") & _INTERDITS_ARGS:
        refus("les arguments ne peuvent contenir ni apostrophe, ni `, ni retour à la ligne")
    if not a.installer_file:
        refus("choisissez le fichier d'installation")
    for f in (a.installer_file, a.installer_config_file):
        if not f:
            continue
        if not _nom_installeur_valide(f):
            refus(f"nom de fichier refusé : {f}")
        if not (INSTALLEURS_DIR / f).is_file():
            refus(f"fichier absent d'OSIRIS : {f} (envoyez-le d'abord)")
    if a.install_type == "msi" and not a.installer_file.lower().endswith(".msi"):
        refus("un type MSI attend un fichier .msi")
    if a.install_type == "exe" and not a.installer_file.lower().endswith(".exe"):
        refus("un type EXE attend un fichier .exe")


def _app_dict(a: Application) -> dict:
    return {"id": a.id, "name": a.name, "winget_id": a.winget_id,
            "apt_package": a.apt_package, "category": a.category, "icon": a.icon,
            "install_type": a.install_type, "installer_file": a.installer_file,
            "installer_config_file": a.installer_config_file, "install_args": a.install_args,
            "detect_name": a.detect_name,
            "linux_post_install": a.linux_post_install,
            "linux_source": a.linux_source or "apt", "linux_repo": a.linux_repo,
            "linux_repo_key": a.linux_repo_key, "snap_classic": a.snap_classic,
            "linux_user_script": a.linux_user_script,
            # L'interface propose alors de choisir le profil WithSecure dans le profil.
            "licence_org": licences.MARQUEUR_CLE in (a.install_args or "")}


@app.get("/apps", dependencies=[Depends(get_current_user)])
def get_apps():
    with Session(engine) as session:
        return [_app_dict(a) for a in session.exec(select(Application).order_by(Application.category, Application.name)).all()]


@app.post("/apps", status_code=201)
def create_app(body: ApplicationCreate, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        app_obj = Application(**body.model_dump())
        _valider_source_linux(app_obj)
        _valider_installeur_windows(app_obj)
        session.add(app_obj)
        session.commit()
        session.refresh(app_obj)
        return _app_dict(app_obj)


@app.patch("/apps/{app_id}")
def patch_app(app_id: int, body: ApplicationPatch, current_user: User = Depends(require_admin)):
    """Met à jour une application du catalogue (ex: son script de post-installation Linux)."""
    with Session(engine) as session:
        app_obj = session.get(Application, app_id)
        if not app_obj:
            raise HTTPException(status_code=404, detail="Application introuvable")
        for field, value in body.model_dump(exclude_unset=True).items():
            if value is not None:
                setattr(app_obj, field, value)
        _valider_source_linux(app_obj)
        _valider_installeur_windows(app_obj)
        session.add(app_obj)
        session.commit()
        session.refresh(app_obj)
        return _app_dict(app_obj)


@app.get("/apps/installeurs", dependencies=[Depends(require_admin)])
def lister_installeurs():
    """Fichiers d'installation déposés sur OSIRIS, et les applications qui s'en servent."""
    with Session(engine) as session:
        apps_ = session.exec(select(Application)).all()
    fichiers = []
    for p in sorted(INSTALLEURS_DIR.iterdir()) if INSTALLEURS_DIR.is_dir() else []:
        if not p.is_file() or not _nom_installeur_valide(p.name):
            continue
        st = p.stat()
        fichiers.append({
            "nom": p.name, "taille": st.st_size,
            "modifie_le": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
            "utilise_par": [a.name for a in apps_ if p.name in (a.installer_file, a.installer_config_file)],
        })
    return fichiers


@app.post("/apps/installeurs", status_code=201)
async def envoyer_installeur(fichier: UploadFile, remplacer: bool = False,
                             current_user: User = Depends(require_admin)):
    """Dépose un installeur (MSI/EXE) ou son fichier compagnon sur OSIRIS.

    Remplacer un fichier existant change ce que recevront TOUS les prochains
    déploiements des applications qui s'en servent : il faut le demander
    explicitement, et c'est tracé.
    """
    nom = Path(fichier.filename or "").name
    if not _nom_installeur_valide(nom):
        raise HTTPException(status_code=422, detail=(
            "Nom de fichier refusé : lettres, chiffres, . _ - seulement, extension "
            + ", ".join(EXTENSIONS_INSTALLEUR)))
    INSTALLEURS_DIR.mkdir(parents=True, exist_ok=True)
    cible = INSTALLEURS_DIR / nom
    existait = cible.exists()
    if existait and not remplacer:
        raise HTTPException(status_code=409, detail=f"{nom} existe déjà sur OSIRIS : cochez « remplacer » pour l'écraser.")
    # Écrit à côté puis renommé : un envoi coupé ne laisse jamais un installeur
    # tronqué à la place du bon.
    tmp = INSTALLEURS_DIR / f".{nom}.{secrets.token_hex(4)}.partiel"
    taille = 0
    sha = hashlib.sha256()
    try:
        with open(tmp, "wb") as out:
            while bloc := await fichier.read(1024 * 1024):
                taille += len(bloc)
                sha.update(bloc)
                out.write(bloc)
        if taille == 0:
            raise HTTPException(status_code=422, detail="Fichier vide")
        os.replace(tmp, cible)
    finally:
        tmp.unlink(missing_ok=True)
    with Session(engine) as session:
        _log(session, current_user, "replace_installer" if existait else "upload_installer",
             details={"fichier": nom, "taille": taille, "sha256": sha.hexdigest()})
        session.commit()
    return {"nom": nom, "taille": taille, "sha256": sha.hexdigest(), "remplace": existait}


@app.delete("/apps/{app_id}", status_code=204)
def delete_app(app_id: int, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        app_obj = session.get(Application, app_id)
        if not app_obj:
            raise HTTPException(status_code=404, detail="Application introuvable")
        session.delete(app_obj)
        session.commit()


def _image_dict(img: OsImage) -> dict:
    return {
        "id": img.id, "name": img.name, "version": img.version,
        "os": img.os, "status": img.status, "progress": img.progress,
        "nfs_path": img.nfs_path, "wim_name": img.wim_name, "error": img.error,
        "created_at": img.created_at.isoformat(),
    }


@app.get("/images", dependencies=[Depends(get_current_user)])
def get_images():
    with Session(engine) as session:
        return [_image_dict(i) for i in session.exec(select(OsImage)).all()]


@app.post("/images", status_code=201)
async def create_image(body: ImageCreate, current_user: User = Depends(require_admin)):
    if body.os not in ("ubuntu", "windows", "debian"):
        raise HTTPException(status_code=400, detail="OS invalide : ubuntu, debian ou windows")
    with Session(engine) as session:
        image = OsImage(
            name=body.name, version=body.version,
            os=body.os, iso_url=body.iso_url,
            wim_name=body.wim_name.strip() if body.os == "windows" else "",
            # Plus de NFS : Ubuntu démarre en HTTP (url=), voir _process_ubuntu.
            nfs_path="",
        )
        session.add(image)
        _log(session, current_user, "create_image", details={"name": body.name, "version": body.version})
        session.commit()
        session.refresh(image)
        image_id = image.id
        result = _image_dict(image)
    await arq_pool.enqueue_job("download_iso", image_id)
    return result


# ── Envoi d'une ISO depuis le poste de l'administrateur ───────────────────────
# Le corps de la requête EST le fichier (pas de multipart) : il est écrit sur le
# disque au fil de l'eau, sans passer par /tmp ni par la mémoire, puis l'image
# suit le même chemin qu'une ISO téléchargée (file://, worker download_iso).
ISO_DIR = Path(os.environ.get("OSIRIS_ISO_DIR", "/srv/data/isos"))
_VERSION_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_MARGE_EXTRACTION = 1024 ** 3


def _nom_iso_libre(dossier: Path, fichier: str) -> Path:
    """Nom sûr dans `dossier` : caractères simples, extension .iso, jamais un
    fichier existant écrasé (suffixe -2, -3…)."""
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(fichier).name).strip("._") or "image"
    if base.lower().endswith(".iso"):
        base = base[:-4]
    cible, n = dossier / f"{base}.iso", 2
    while cible.exists():
        cible, n = dossier / f"{base}-{n}.iso", n + 1
    return cible


def _est_une_iso(chemin: Path) -> bool:
    """Signature ISO 9660 (CD001) ou UDF (BEA01) au secteur 16 : un autre fichier
    renommé en .iso n'irait pas plus loin que l'extraction, en erreur obscure."""
    with open(chemin, "rb") as f:
        f.seek(32769)
        return f.read(5) in (b"CD001", b"BEA01")


def _go(octets: int) -> str:
    return f"{octets / 1024 ** 3:.1f} Go".replace(".", ",")


@app.post("/images/televerser", status_code=201)
async def televerser_image(request: Request, name: str, version: str, os_name: str = Query(alias="os"),
                           fichier: str = "", wim_name: str = "",
                           current_user: User = Depends(require_admin)):
    if os_name not in ("ubuntu", "windows", "debian"):
        raise HTTPException(status_code=422, detail="Système invalide : ubuntu, debian ou windows")
    if not name.strip():
        raise HTTPException(status_code=422, detail="Donnez un nom à l'image")
    if not _VERSION_IMAGE.match(version):
        raise HTTPException(status_code=422, detail="Version : lettres, chiffres, . _ - seulement (ex : 25H2)")
    if not fichier.lower().endswith(".iso"):
        raise HTTPException(status_code=422, detail="Seul un fichier .iso peut être envoyé ici")
    try:
        taille = int(request.headers.get("content-length", ""))
    except ValueError:
        raise HTTPException(status_code=411, detail="Taille du fichier inconnue : envoi refusé")
    if taille <= 0:
        raise HTTPException(status_code=422, detail="Fichier vide")

    ISO_DIR.mkdir(parents=True, exist_ok=True)
    # L'ISO, puis ce qu'on en extrait (image Windows ou copie servie pour Linux) :
    # le double, plus une marge. Mieux vaut refuser maintenant qu'à 90 %.
    libre = shutil.disk_usage(ISO_DIR).free
    besoin = 2 * taille + _MARGE_EXTRACTION
    if libre < besoin:
        raise HTTPException(status_code=507, detail=(
            f"Place insuffisante sur le serveur : {_go(libre)} libres, il en faut {_go(besoin)} "
            "(l'ISO, puis ce qu'OSIRIS en extrait). Libérez de la place ou agrandissez le disque."))

    cible = _nom_iso_libre(ISO_DIR, fichier)
    partiel = ISO_DIR / f".{cible.name}.{secrets.token_hex(4)}.partiel"
    recu, tampon = 0, bytearray()
    try:
        with open(partiel, "wb") as out:
            async for bloc in request.stream():
                tampon += bloc
                recu += len(bloc)
                if recu > taille:
                    raise HTTPException(status_code=400, detail="Le fichier reçu dépasse la taille annoncée")
                if len(tampon) >= 8 * 1024 * 1024:
                    await asyncio.to_thread(out.write, tampon)
                    tampon = bytearray()
            if tampon:
                await asyncio.to_thread(out.write, tampon)
        if recu != taille:
            raise HTTPException(status_code=400, detail=(
                f"Envoi incomplet ({_go(recu)} reçus sur {_go(taille)}) : relancez-le"))
        if not await asyncio.to_thread(_est_une_iso, partiel):
            raise HTTPException(status_code=422, detail="Ce fichier n'est pas une image ISO (signature absente)")
        os.replace(partiel, cible)
    except ClientDisconnect:
        # Onglet fermé, réseau coupé : rien n'est gardé, et ce n'est pas une panne.
        logging.getLogger("osiris.images").info("Envoi d'ISO interrompu par le navigateur après %s octets sur %s (%s)", recu, taille, cible.name)
        raise HTTPException(status_code=400, detail="Envoi interrompu")
    finally:
        partiel.unlink(missing_ok=True)

    with Session(engine) as session:
        image = OsImage(name=name.strip(), version=version, os=os_name, iso_url=f"file://{cible}",
                        wim_name=wim_name.strip() if os_name == "windows" else "", nfs_path="")
        session.add(image)
        _log(session, current_user, "upload_image",
             details={"name": image.name, "version": version, "fichier": cible.name, "taille": taille})
        session.commit()
        session.refresh(image)
        image_id = image.id
        result = _image_dict(image)
    await arq_pool.enqueue_job("download_iso", image_id)
    return result


# ── Envoi d'une ISO par morceaux, reprenable ──────────────────────────────────
# Une connexion faible ne passe pas 7 Go d'un seul tenant. Le navigateur ouvre un
# envoi (identifiant tiré du nom, de la taille et de la date du fichier : rechoisir
# le même fichier retrouve le même envoi), pousse des morceaux à la suite, puis le
# termine. Ce qui est reçu reste sur le disque : une coupure ne coûte que le
# morceau en cours, même onglet fermé. Rien en base : l'état est dans les fichiers.
ENVOIS_DIR_NOM = ".envois"
MORCEAU_MAX = 64 * 1024 * 1024
ENVOI_ABANDONNE_JOURS = 7
_ID_ENVOI = re.compile(r"^[0-9a-f]{24}$")


def _envois_dir() -> Path:
    d = ISO_DIR / ENVOIS_DIR_NOM
    d.mkdir(parents=True, exist_ok=True)
    return d


def _envoi(ident: str) -> tuple[Path, Path, dict]:
    if not _ID_ENVOI.match(ident):
        raise HTTPException(status_code=404, detail="Envoi introuvable")
    meta, data = _envois_dir() / f"{ident}.json", _envois_dir() / f"{ident}.partiel"
    if not meta.is_file():
        raise HTTPException(status_code=404, detail="Envoi introuvable : il a été terminé, abandonné ou effacé")
    if not data.exists():
        data.touch()
    return meta, data, json.loads(meta.read_text(encoding="utf-8"))


def _decrire_envoi(ident: str, infos: dict, data: Path) -> dict:
    return {"id": ident, "fichier": infos["fichier"], "taille": infos["taille"],
            "recu": data.stat().st_size if data.exists() else 0,
            "name": infos["name"], "version": infos["version"], "os": infos["os"],
            "wim_name": infos.get("wim_name", ""), "commence_le": infos["commence_le"]}


def _purger_envois_abandonnes() -> None:
    limite = datetime.now().timestamp() - ENVOI_ABANDONNE_JOURS * 86400
    for meta in _envois_dir().glob("*.json"):
        data = meta.with_suffix(".partiel")
        derniere = max(meta.stat().st_mtime, data.stat().st_mtime if data.exists() else 0)
        if derniere < limite:
            data.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)


class EnvoiOuverture(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fichier: str
    taille: int
    modifie_le: int = 0          # date du fichier côté poste (ms) : distingue deux fichiers de même nom
    name: str
    version: str
    os: str
    wim_name: str = ""


@app.get("/images/envois")
def lister_envois(current_user: User = Depends(require_admin)):
    """Envois commencés et pas terminés : l'écran propose de les reprendre."""
    _purger_envois_abandonnes()
    out = []
    for meta in sorted(_envois_dir().glob("*.json")):
        out.append(_decrire_envoi(meta.stem, json.loads(meta.read_text(encoding="utf-8")), meta.with_suffix(".partiel")))
    return out


@app.post("/images/envois")
def ouvrir_envoi(body: EnvoiOuverture, current_user: User = Depends(require_admin)):
    if body.os not in ("ubuntu", "windows", "debian"):
        raise HTTPException(status_code=422, detail="Système invalide : ubuntu, debian ou windows")
    if not body.name.strip():
        raise HTTPException(status_code=422, detail="Donnez un nom à l'image")
    if not _VERSION_IMAGE.match(body.version):
        raise HTTPException(status_code=422, detail="Version : lettres, chiffres, . _ - seulement (ex : 25H2)")
    if not body.fichier.lower().endswith(".iso"):
        raise HTTPException(status_code=422, detail="Seul un fichier .iso peut être envoyé ici")
    if body.taille <= 0:
        raise HTTPException(status_code=422, detail="Fichier vide")
    ident = hashlib.sha256(f"{body.fichier}|{body.taille}|{body.modifie_le}".encode()).hexdigest()[:24]
    meta, data = _envois_dir() / f"{ident}.json", _envois_dir() / f"{ident}.partiel"
    deja = data.stat().st_size if data.exists() else 0
    libre = shutil.disk_usage(ISO_DIR).free
    besoin = 2 * body.taille + _MARGE_EXTRACTION - deja
    if libre < besoin:
        raise HTTPException(status_code=507, detail=(
            f"Place insuffisante sur le serveur : {_go(libre)} libres, il en faut {_go(besoin)} "
            "(l'ISO, puis ce qu'OSIRIS en extrait). Libérez de la place ou agrandissez le disque."))
    infos = body.model_dump()
    infos["name"] = body.name.strip()
    infos["commence_le"] = (json.loads(meta.read_text(encoding="utf-8"))["commence_le"] if meta.is_file()
                            else datetime.now(timezone.utc).isoformat())
    meta.write_text(json.dumps(infos), encoding="utf-8")
    data.touch()
    return _decrire_envoi(ident, infos, data)


@app.put("/images/envois/{ident}")
async def envoyer_morceau(ident: str, debut: int, request: Request, current_user: User = Depends(require_admin)):
    """Ajoute un morceau à la suite. `debut` doit être ce que le serveur a déjà :
    sinon 409 avec ce qu'il a, et le navigateur repart de là."""
    meta, data, infos = _envoi(ident)
    recu = data.stat().st_size
    if debut != recu:
        raise HTTPException(status_code=409, detail={"recu": recu})
    ecrit = 0
    try:
        with open(data, "ab") as out:
            tampon = bytearray()
            async for bloc in request.stream():
                tampon += bloc
                ecrit += len(bloc)
                if ecrit > MORCEAU_MAX or recu + ecrit > infos["taille"]:
                    raise HTTPException(status_code=413, detail="Morceau trop grand ou au-delà de la taille du fichier")
                if len(tampon) >= 8 * 1024 * 1024:
                    await asyncio.to_thread(out.write, tampon)
                    tampon = bytearray()
            if tampon:
                await asyncio.to_thread(out.write, tampon)
    except (ClientDisconnect, HTTPException) as e:
        # Un morceau à moitié écrit est retiré : la suite repartira d'une frontière nette.
        with open(data, "ab") as out:
            out.truncate(recu)
        if isinstance(e, HTTPException):
            raise
        raise HTTPException(status_code=400, detail="Morceau interrompu")
    os.utime(meta)
    return {"recu": recu + ecrit}


@app.post("/images/envois/{ident}/terminer", status_code=201)
async def terminer_envoi(ident: str, current_user: User = Depends(require_admin)):
    meta, data, infos = _envoi(ident)
    recu = data.stat().st_size
    if recu != infos["taille"]:
        raise HTTPException(status_code=409, detail={"recu": recu})
    if not await asyncio.to_thread(_est_une_iso, data):
        data.unlink(missing_ok=True)
        meta.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="Ce fichier n'est pas une image ISO (signature absente)")
    cible = _nom_iso_libre(ISO_DIR, infos["fichier"])
    os.replace(data, cible)
    meta.unlink(missing_ok=True)
    with Session(engine) as session:
        image = OsImage(name=infos["name"], version=infos["version"], os=infos["os"], iso_url=f"file://{cible}",
                        wim_name=infos.get("wim_name", "").strip() if infos["os"] == "windows" else "", nfs_path="")
        session.add(image)
        _log(session, current_user, "upload_image",
             details={"name": image.name, "version": image.version, "fichier": cible.name, "taille": recu})
        session.commit()
        session.refresh(image)
        image_id = image.id
        result = _image_dict(image)
    await arq_pool.enqueue_job("download_iso", image_id)
    return result


@app.delete("/images/envois/{ident}", status_code=204)
def abandonner_envoi(ident: str, current_user: User = Depends(require_admin)):
    meta, data, _ = _envoi(ident)
    data.unlink(missing_ok=True)
    meta.unlink(missing_ok=True)


@app.delete("/images/{image_id}", status_code=204)
def delete_image(image_id: int, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        image = session.get(OsImage, image_id)
        if not image:
            raise HTTPException(status_code=404, detail="Image introuvable")
        _log(session, current_user, "delete_image", details={"name": image.name})
        iso = _iso_a_supprimer(session, image)
        session.delete(image)
        session.commit()
    # L'ISO envoyée pour cette image partirait sinon nulle part (7 Go chacune).
    # Seulement dans le dossier des ISO, et si aucune autre image ne s'en sert.
    if iso is not None:
        iso.unlink(missing_ok=True)


def _iso_a_supprimer(session: Session, image: OsImage) -> Optional[Path]:
    if not image.iso_url.startswith("file://"):
        return None
    chemin = Path(image.iso_url[len("file://"):])
    try:
        if chemin.resolve().parent != ISO_DIR.resolve():
            return None
    except OSError:
        return None
    autres = session.exec(select(OsImage).where(OsImage.iso_url == image.iso_url, OsImage.id != image.id)).first()
    return None if autres else chemin


# ── Health ─────────────────────────────────────────────────────────────────────

def version_osiris() -> str:
    """La version installée, lue dans le fichier VERSION à la racine du dépôt
    (« 2026.12.1 » : année, mois, numéro dans le mois). /health répondait
    « 1.0.0 » en dur : rien ne disait au client quelle version il faisait tourner
    (décision « OSIRIS chez un client », 04/12). Relue à chaque appel : une mise à
    jour change le fichier avant de redémarrer l'API, jamais l'inverse."""
    try:
        return (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip() or "inconnue"
    except OSError:
        return "inconnue"


@app.get("/health")
def health():
    try:
        with Session(engine) as s:
            s.exec(select(User).limit(1))
        db = "ok"
    except Exception:
        db = "error"
    # `winpe` est volontairement à part de `status` : une ISO périmée n'empêche
    # pas le service de fonctionner, elle fait silencieusement déployer un vieux
    # WinPE. C'est une alerte, pas une indisponibilité — et une sonde doit
    # pouvoir distinguer les deux.
    return {"status": "ok" if db == "ok" else "degraded", "db": db,
            "version": version_osiris(), "winpe": etat_iso_winpe(),
            # Ce dont les PC ont besoin (boot.wim), à part de l'ISO des VM : un
            # serveur sans hyperviseur n'a jamais d'ISO, et ses PC s'installent.
            "winpe_pc": "ok" if os.path.isfile(WINPE_BOOT_WIM_PATH) else "absent",
            # Meme logique que `winpe`, et volontairement hors de `status` : des
            # VM muettes n'empechent pas le service de fonctionner, elles disent
            # qu'un deploiement a echoue sans le dire. C'est une alerte, pas une
            # indisponibilite.
            "deploiements_muets": deploiements_muets()}


# ── État d'OSIRIS (Administration > OSIRIS > État) ─────────────────────────────
# Le serveur se contrôle lui-même (cf. etat.py) : la page détaillée pour les
# administrateurs, un résumé chiffré pour le voyant de l'en-tête, vu de tous.

def _collecter_etat() -> list:
    hyperviseurs = 0
    try:
        with Session(engine) as s:
            s.exec(select(User).limit(1))
            hyperviseurs = s.exec(select(func.count()).select_from(Hypervisor)).one()
        base_ok = True
    except Exception:
        base_ok = False
    return (etat_osiris.services(base_ok)
            + etat_osiris.deploiement(etat_iso_winpe(), deploiements_muets() if base_ok else 0, hyperviseurs)
            + etat_osiris.sauvegarde()
            + etat_osiris.disques()
            + etat_osiris.https(_url_https(), _osiris_ip(), reglages.tester_https)
            + etat_osiris.integrations(zabbix.zabbix_configure(), _glpi_serveur()))


@app.get("/etat")
def lire_etat(actualiser: bool = False, current_user: User = Depends(require_admin)):
    return etat_osiris.etat(_collecter_etat, version_osiris(), forcer=actualiser)


@app.get("/etat/resume")
def lire_etat_resume(current_user: User = Depends(get_current_user)):
    """Le voyant de l'en-tête : des chiffres, aucun détail (un technicien n'a pas
    à lire les chemins du serveur ni l'état des sauvegardes)."""
    e = etat_osiris.etat(_collecter_etat, version_osiris())
    return {"version": e["version"], "resume": e["resume"], "genere_le": e["genere_le"]}


# Ce qui ne doit JAMAIS sortir dans un diagnostic, même s'il traîne dans une ligne
# de journal de déploiement : la clé ou la valeur est remplacée, le nom gardé.
_SECRETS_JOURNAL = (
    (re.compile(r"osiris_sk_[A-Za-z0-9_\-]+"), "osiris_sk_[masqué]"),
    (re.compile(r"(Bearer|Basic)\s+\S+"), r"\1 [masqué]"),
    (re.compile(r"(?i)\b(jeton|token|password|passwd|mot.de.passe|secret)(\s*[=:]\s*)\S+"),
     r"\1\2[masqué]"),
)


def _expurger(ligne: str) -> str:
    for motif, remplacement in _SECRETS_JOURNAL:
        ligne = motif.sub(remplacement, ligne)
    return ligne


@app.get("/etat/diagnostic")
def exporter_diagnostic(current_user: User = Depends(require_admin)):
    """Un fichier à envoyer au support : l'état, les réglages (jamais les
    secrets), et les machines en échec avec la fin de leur journal. Les journaux
    système n'y sont pas (fermés à l'API) : `installer-manager.sh diagnostic`."""
    import platform
    e = etat_osiris.etat(_collecter_etat, version_osiris(), forcer=True)
    with Session(engine) as session:
        machines = session.exec(
            select(Machine).where((Machine.status == "failed") | (Machine.smoke_status == "warnings"))
            .order_by(Machine.id.desc()).limit(10)).all()
        en_echec = []
        for m in machines:
            lignes = session.exec(
                select(DeployLogLine).where(DeployLogLine.mac == m.mac, DeployLogLine.run == m.deploy_log_run)
                .order_by(DeployLogLine.id.desc()).limit(40)).all()
            en_echec.append({"hostname": m.hostname, "os": m.os, "statut": m.status,
                             "verifications": m.smoke_status,
                             "journal": [_expurger(l.line) for l in reversed(lignes)]})
        _log(session, current_user, "diagnostic_exporte")
        session.commit()
    corps = {
        "osiris": {"version": e["version"], "genere_le": e["genere_le"],
                   "python": platform.python_version(), "systeme": platform.platform()},
        "etat": e,
        "reglages": [reglages.decrire(g) for g in reglages.GROUPES],
        "machines_en_echec": en_echec,
        "a_completer": "Journaux système : sudo /opt/osiris/deploy/manager/installer-manager.sh diagnostic",
    }
    nom = f"osiris-diagnostic-{datetime.now().strftime('%Y%m%d-%H%M')}.json"
    return Response(content=json.dumps(corps, ensure_ascii=False, indent=2),
                    media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{nom}"'})


# ── Réglages du serveur (Administration > OSIRIS > Réglages) ───────────────────
# Zabbix, GLPI et l'adresse HTTPS : propres à chaque client, ils se règlent dans
# l'interface au lieu du .env (cf. reglages.py). Administrateurs seulement.

class ReglagesSaisie(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Valeurs à enregistrer. Un secret absent (ou vide pour « Tester ») garde la
    # valeur actuelle : il n'est jamais réaffiché, donc jamais renvoyé tel quel.
    valeurs: dict[str, str] = {}
    # Clés rendues au .env : la saisie de l'interface est effacée.
    retirer: list[str] = []


def _groupe_reglages(groupe: str) -> str:
    if groupe not in reglages.GROUPES:
        raise HTTPException(404, f"Groupe de réglages inconnu : {groupe}")
    return groupe


@app.get("/reglages")
def lire_reglages(current_user: User = Depends(require_admin)):
    return [reglages.decrire(g) for g in reglages.GROUPES]


@app.put("/reglages/{groupe}")
def enregistrer_reglages(groupe: str, body: ReglagesSaisie,
                         current_user: User = Depends(require_admin)):
    groupe = _groupe_reglages(groupe)
    try:
        propres = reglages.valider(groupe, body.valeurs)
        with Session(engine) as session:
            touchees = reglages.enregistrer(session, groupe, propres, body.retirer,
                                            current_user.email)
            if touchees:
                # Les clés seulement : le jeton Zabbix n'a rien à faire dans l'audit.
                _log(session, current_user, "reglages", details={"groupe": groupe, "cles": touchees})
            session.commit()
    except ValueError as e:
        raise HTTPException(422, str(e))
    reglages.vider_cache()
    if groupe == "zabbix" and "ZABBIX_API_URL" in touchees:
        zabbix.oublier_version()
    return reglages.decrire(groupe)


@app.post("/reglages/{groupe}/tester")
async def tester_reglages(groupe: str, body: ReglagesSaisie,
                          current_user: User = Depends(require_admin)):
    """Essaie la saisie EN COURS, avant de l'enregistrer (rien n'est écrit, ni
    ici ni dans Zabbix)."""
    groupe = _groupe_reglages(groupe)
    try:
        valeurs = reglages.valeurs_a_tester(groupe, body.valeurs)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if groupe == "zabbix":
        verifs = await run_in_threadpool(zabbix.tester, valeurs)
    elif groupe == "glpi":
        verifs = await run_in_threadpool(reglages.tester_glpi, valeurs)
    else:
        verifs = await run_in_threadpool(reglages.tester_https, valeurs, _osiris_ip())
    return {"verifications": verifs,
            "reussi": all(v["etat"] != "echec" for v in verifs)}


# ── Boot iPXE ──────────────────────────────────────────────────────────────────

_winpe_log = logging.getLogger("osiris.winpe")
_hv_log    = logging.getLogger("osiris.hypervisor")


def _winpe_driver_initrd_lines() -> str:
    """Lignes iPXE livrant les pilotes réseau WinPE à wimboot.

    wimboot injecte tout fichier `initrd` supplémentaire dans `\\Windows\\System32\\`
    de l'image démarrée, sans jamais modifier boot.wim. C'est ce qui remplace
    l'ancienne cuisson des pilotes dans le WIM : y ajouter un dossier racine
    `\\drivers\\` produisait un WIM que wimboot ne démarrait plus (constaté le
    2026-07-22 sur ZBook Firefly G8), tout en obligeant à réécrire 600 Mo à
    chaque import d'ISO. startnet.cmd fait ensuite `drvload` sur ces .inf.

    Les fichiers sont aplatis (System32 est un espace de noms plat) : un .inf et
    ses .sys/.cat se retrouvent donc côte à côte, ce dont drvload a besoin.
    """
    if not os.path.isdir(WINPE_DRIVERS_PATH):
        return ""

    lines: list[str] = []
    seen: dict[str, str] = {}
    for root, _, files in os.walk(WINPE_DRIVERS_PATH):
        for name in sorted(files):
            full = os.path.join(root, name)
            rel  = os.path.relpath(full, WINPE_DRIVERS_PATH)
            # Collision de noms : System32 étant plat, deux pilotes homonymes
            # s'écraseraient en silence. On garde le premier et on le signale.
            if name.lower() in seen:
                _winpe_log.warning(
                    "Pilote WinPE ignoré (nom déjà utilisé par %s) : %s",
                    seen[name.lower()], rel,
                )
                continue
            seen[name.lower()] = rel
            url = f"{OSIRIS_BASE_URL}/static/winpe-drivers/{quote(rel)}"
            lines.append(f"initrd --name {name} {url} {name}\n")
    return "".join(lines)


def _winpe_net_infs() -> list[str]:
    """Noms des .inf réseau livrés à WinPE (ceux que wimboot dépose à plat dans
    X:\\Windows\\System32), pour les recopier dans le Windows installé.

    Sans eux, un PC dont la carte n'est connue que de ces pilotes démarre son
    Windows SANS réseau : ni domaine, ni premier démarrage, ni rapport à OSIRIS
    (HP G1i, carte Intel I226, 23/11/2026). Même règle de collision de noms que
    `_winpe_driver_initrd_lines` : le premier gagne. Noms limités à un jeu de
    caractères sans effet pour cmd (ils sont écrits dans le script WinPE)."""
    if not os.path.isdir(WINPE_DRIVERS_PATH):
        return []
    vus: dict[str, str] = {}
    for root, _, files in os.walk(WINPE_DRIVERS_PATH):
        for name in sorted(files):
            vus.setdefault(name.lower(), name)
    return sorted(n for n in vus.values()
                  if n.lower().endswith(".inf") and re.fullmatch(r"[A-Za-z0-9._-]+", n))


WINPE_DIAGNOSTIC = os.environ.get("OSIRIS_WINPE_DIAGNOSTIC", "/etc/osiris/winpe-diagnostic")


def _options_diagnostic_winpe(clean_mac: str) -> Optional[set[str]]:
    """Options de démarrage commenté pour ce PC, ou None s'il n'est pas listé.

    Fichier : une MAC par ligne, suivie de mots-clés facultatifs, `#` = commentaire.
    Relu à chaque /boot : s'active sans redémarrer l'API.
      `classique` : imposer le bootmgfw.efi classique au lieu du bootmgfw_EX.efi
                    que wimboot préfère quand boot.wim contient les deux.
      `sanboot`   : démarrer l'ISO WinPE par iPXE, sans wimboot du tout.
      `pasapas`   : WinPE s'arrête à chaque étape de startnet (voir _WINPE_PASAPAS)."""
    try:
        with open(WINPE_DIAGNOSTIC) as f:
            for l in f:
                mots = l.split("#")[0].split()
                if not mots:
                    continue
                try:
                    if validate_mac(mots[0]) == clean_mac:
                        return {m.lower() for m in mots[1:]}
                except HTTPException:
                    continue
    except OSError:
        pass
    return None


# Démarrage pas à pas (option `pasapas`) : wimboot injecte ces deux fichiers dans
# X:\Windows\System32. winpeshl.ini remplace le lancement automatique de
# startnet.cmd par un cmd /k (la fenêtre ne se ferme pas : un WinPE dont le cmd se
# termine redémarre) qui joue osiris-diag.cmd : chaque étape s'affiche et attend
# une touche, puis le vrai startnet.cmd prend la suite. AutoReboot=0 d'abord, pour
# qu'un plantage laisse son écran bleu (et son code) au lieu de redémarrer.
_WINPE_PASAPAS = {
    "winpeshl.ini": (
        "[LaunchApps]\n"
        "%SYSTEMROOT%\\System32\\cmd.exe, /k %SYSTEMROOT%\\System32\\osiris-diag.cmd\n"),
    "osiris-diag.cmd": (
        "@echo off\n"
        "title OSIRIS - diagnostic pas a pas\n"
        "echo [OSIRIS-DIAG] WinPE a demarre. Photographiez l ecran AVANT chaque touche.\n"
        "reg add HKLM\\SYSTEM\\CurrentControlSet\\Control\\CrashControl /v AutoReboot /t REG_DWORD /d 0 /f >nul 2>&1\n"
        "echo [OSIRIS-DIAG] Etape 1/3 : pilotes injectes, un par un\n"
        "for %%i in (X:\\Windows\\System32\\*.inf) do (\n"
        "  echo    - %%~nxi\n"
        "  drvload \"%%i\"\n"
        ")\n"
        "echo [OSIRIS-DIAG] Etape 1/3 terminee.\n"
        "pause\n"
        "echo [OSIRIS-DIAG] Etape 2/3 : wpeinit (detection du materiel et du reseau)\n"
        "wpeinit\n"
        "echo [OSIRIS-DIAG] Etape 2/3 terminee.\n"
        "ipconfig\n"
        "pause\n"
        "echo [OSIRIS-DIAG] Etape 3/3 : deploiement normal (startnet.cmd)\n"
        "call X:\\Windows\\System32\\startnet.cmd\n"
        "echo [OSIRIS-DIAG] startnet.cmd a rendu la main. Fenetre laissee ouverte.\n"),
}


def _winpe_chain_lines(diagnostic: bool = False, bootmgr_classique: bool = False,
                       pasapas: bool = False) -> str:
    """Lignes iPXE qui chargent WinPE via wimboot (identiques pour toute machine).

    `diagnostic` : wimboot s'arrête (`pause`) avant de passer la main à Windows,
    pour qu'on puisse LIRE ses messages — ils défilent sinon en une fraction de
    seconde, et le PC qui refuse WinPE repart sur son disque sans rien laisser voir
    (incidents du 04/11 et du 17/11/2026).

    `bootmgr_classique` : un fichier nommé bootx64.efi passe avant tout chez wimboot,
    qui n'extrait alors plus rien de boot.wim. Sans lui, il lance bootmgfw_EX.efi
    (dossier Boot/EFI_EX) dès que boot.wim le contient."""
    if pasapas:
        return (_winpe_chain_lines(diagnostic, bootmgr_classique)
                + "".join(f"initrd --name {n} {OSIRIS_BASE_URL}/boot-diagnostic/{n} {n}\n"
                          for n in _WINPE_PASAPAS))
    if bootmgr_classique:
        return (_winpe_chain_lines(diagnostic)
                + f"initrd --name bootx64.efi {OSIRIS_BASE_URL}/static/winpe/bootmgfw.efi bootx64.efi\n")
    if diagnostic:
        return (
            "echo [OSIRIS] MODE DIAGNOSTIC : wimboot va s arreter avant Windows.\n"
            "echo [OSIRIS] Photographiez chaque ecran, puis appuyez sur une touche.\n"
            "prompt --timeout 30000 [OSIRIS] Touche pour continuer... || echo [OSIRIS] (suite)\n"
            + _winpe_chain_lines().replace(
                f"kernel {OSIRIS_BASE_URL}/static/wimboot\n",
                f"kernel {OSIRIS_BASE_URL}/static/wimboot pause\n", 1)
        )
    return (
        f"kernel {OSIRIS_BASE_URL}/static/wimboot\n"
        f"initrd --name bootmgr {OSIRIS_BASE_URL}/static/winpe/bootmgr bootmgr\n"
        # bootmgr.efi est le chargeur UEFI. L'exemple de référence de wimboot passe
        # LES DEUX chargeurs ; on ne servait que celui du BIOS.
        f"initrd --name bootmgr.efi {OSIRIS_BASE_URL}/static/winpe/bootmgr.efi bootmgr.efi\n"
        f"initrd --name BCD {OSIRIS_BASE_URL}/static/winpe/boot/bcd BCD\n"
        f"initrd --name boot.sdi {OSIRIS_BASE_URL}/static/winpe/boot/boot.sdi boot.sdi\n"
        f"initrd --name boot.wim {OSIRIS_BASE_URL}/static/winpe/sources/boot.wim boot.wim\n"
        # startnet.cmd du jour, injecté par-dessus celui figé dans boot.wim : le
        # corriger ne demande plus de reconstruire boot.wim (voir get_winpe_startnet).
        f"initrd --name startnet.cmd {OSIRIS_BASE_URL}/boot-winpe/startnet.cmd startnet.cmd"
        " || goto osiris_winpe_echec\n"
        + _winpe_driver_initrd_lines()
    )


def _ubuntu_ipxe_lignes(image: Optional[OsImage], clean_mac: str) -> str:
    """Lignes iPXE qui lancent l'installateur Ubuntu, ISO servie en HTTP.

    `url=` : casper télécharge l'ISO entière en RAM puis s'en sert de racine.
    C'est ce qui remplace le NFS (jamais monté en production). Le prix est la
    RAM : d'où l'ISO Server, ≈ 3 Go, et non la Desktop (voir _process_ubuntu).

    `cloud-config-url=/dev/null` : sans lui, cloud-init de l'installateur prend
    `url=` pour SA configuration et retélécharge l'ISO entière pour la lire.

    Sans image prête, on le DIT et on s'arrête. L'ancien repli visait
    /static/vmlinuz, qui n'a jamais existé : le PC affichait un 404 iPXE sans
    rapport apparent avec l'absence d'image.
    """
    if not image:
        return ("echo [OSIRIS] ERREUR : aucune image Ubuntu prete dans OSIRIS (onglet Images)\n"
                "echo [OSIRIS] Rien n'a ete touche sur ce PC. Arret dans 60 s.\n"
                "sleep 60\n"
                "exit 1\n")
    base = f"{OSIRIS_BASE_URL}/static/ubuntu-{image.version}"
    return (
        f"echo [OSIRIS] Chargement {image.name} (ISO en memoire, quelques minutes)...\n"
        f"kernel {base}/vmlinuz initrd=initrd ip=dhcp url={base}/ubuntu.iso "
        f"cloud-config-url=/dev/null autoinstall "
        f"ds=nocloud-net;s={OSIRIS_BASE_URL}/cloud-init/{clean_mac}/\n"
        f"initrd {base}/initrd\n"
    )


# ── Surveillance de WinPE : ne plus jamais laisser un démarrage raté en silence ──
#
# Le 17/11/2026, 5 PC Orion (HP ProBook 4 / EliteBook 6 G1i) ont reçu WinPE, puis
# sont repartis sur le Windows de leur disque : le firmware a refusé WinPE. Aucun
# appel n'est revenu, les fiches sont restées « deploying » pour toujours, et
# l'équipe a dû deviner. Trois filets, du plus précis au plus large :
#   1. iPXE : si `boot` échoue et lui rend la main, il l'affiche à l'écran au lieu
#      de rendre la main au firmware, et rapporte son code d'erreur à /boot ;
#   2. DHCP : le PC qui redemande une adresse sous un nom qui n'est pas celui de
#      WinPE (« DESKTOP-… ») est reparti sur son disque — c'est la preuve lue à la
#      main dans les journaux dnsmasq le 23/11, désormais lue toutes les 30 s ;
#   3. délai : sans rappel de WinPE (/winpe-auto) dans les 10 min, échec. Un
#      démarrage normal rappelle en 2 à 5 min.

WINPE_DELAI_RAPPEL = timedelta(minutes=int(os.environ.get("OSIRIS_WINPE_DELAI_MIN", "10")))
DNSMASQ_LEASES = os.environ.get("OSIRIS_DNSMASQ_LEASES", "/var/lib/misc/dnsmasq.leases")

# Bail DHCP du PC au moment de l'envoi de WinPE : (expiration, nom). Un bail qui
# change ENSUITE signe une nouvelle demande DHCP. En mémoire seulement : perdu au
# redémarrage de l'API, le filet n°3 (le délai, en base) prend alors le relais.
_bail_a_l_envoi: dict[str, tuple[int, str]] = {}


def _utc_naif() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _lire_bail(clean_mac: str) -> Optional[tuple[int, str]]:
    """(expiration, nom annoncé) du bail dnsmasq de cette MAC, ou None.

    Format d'une ligne : `<expiration> <mac> <ip> <nom|*> <client-id>`."""
    try:
        with open(DNSMASQ_LEASES) as f:
            for ligne in f:
                parts = ligne.split()
                if len(parts) >= 4 and parts[1].replace(":", "").lower() == clean_mac:
                    try:
                        return int(parts[0]), parts[3]
                    except ValueError:
                        return None
    except OSError:
        pass
    return None


def _nom_winpe(nom: str) -> bool:
    """Nom DHCP compatible avec WinPE (ou pas de nom du tout : on ne conclut rien)."""
    n = (nom or "").strip().lower()
    return n in ("", "*", "minwinpc") or n.startswith("minint")


def _ipxe_boot_winpe(clean_mac: str, commande: str = "boot") -> str:
    """Fin du script iPXE de WinPE : démarrer, et en cas d'échec le DIRE.

    `commande` : la ligne qui démarre (par défaut `boot`, le noyau wimboot chargé).
    Pas d'accents ni d'apostrophes : la console iPXE ne les affiche pas."""
    return (
        f"{commande} || goto osiris_winpe_echec\n"
        ":osiris_winpe_echec\n"
        "set osiris_err ${errno}\n"
        "echo\n"
        "echo [OSIRIS] ====================================================\n"
        "echo [OSIRIS] ECHEC : WinPE n a pas pu demarrer sur ce PC (erreur ${osiris_err})\n"
        "echo [OSIRIS] Rien n a ete modifie sur le disque.\n"
        "echo [OSIRIS] Inutile de relancer : prenez une PHOTO de cet ecran\n"
        "echo [OSIRIS] et prevenez l equipe OSIRIS. La fiche passe en echec.\n"
        "echo [OSIRIS] ====================================================\n"
        f"imgfetch {OSIRIS_BASE_URL}/boot?mac={clean_mac}&echec=${{osiris_err}} || "
        "echo [OSIRIS] (rapport a OSIRIS impossible)\n"
        "prompt Appuyez sur une touche pour redemarrer sur le disque du PC...\n"
        "exit 1\n"
    )


def _noter_envoi_winpe(clean_mac: str, diagnostic: bool = False,
                       bootmgr_classique: bool = False, sanboot: bool = False,
                       pasapas: bool = False) -> None:
    """Arme la surveillance : WinPE vient d'être envoyé à ce PC."""
    _bail_a_l_envoi[clean_mac] = _lire_bail(clean_mac) or (0, "")
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            return
        machine.winpe_envoye_le = _utc_naif()
        if diagnostic:
            _append_log_line(session, clean_mac, machine.deploy_log_run, _stamp(
                "MODE DIAGNOSTIC (PC listé dans " + WINPE_DIAGNOSTIC + ") : wimboot "
                "s'arrête à l'écran avant Windows. Le retirer de la liste une fois fini."
                + (" Gestionnaire de démarrage CLASSIQUE imposé (bootmgfw.efi, pas _EX)."
                   if bootmgr_classique else "")
                + (" ISO WinPE démarrée SANS wimboot (sanboot iPXE)." if sanboot else "")
                + (" WinPE PAS À PAS (osiris-diag.cmd, écran bleu figé si plantage)."
                   if pasapas else "")))
        _append_log_line(session, clean_mac, machine.deploy_log_run, _stamp(
            "WinPE envoyé au PC. Il doit rappeler OSIRIS d'ici 2 à 5 min — "
            "sinon OSIRIS le signalera ici."))
        session.add(machine)
        session.commit()


def _detacher_lisible(session: Session, machine: Machine) -> None:
    """Recharge puis détache : la machine reste lisible hors session (webhook),
    au lieu d'expirer au commit et de lever DetachedInstanceError plus tard."""
    session.refresh(machine)
    session.expunge(machine)


def _webhook_org(session: Session, machine: Machine) -> str:
    if not machine.organization_id:
        return ""
    org = session.get(Organization, machine.organization_id)
    return org.webhook_url if org else ""


def _declarer_echec_winpe(session: Session, machine: Machine, lignes: list[str]) -> list[str]:
    """Passe la fiche en échec avec son explication (sans commit).

    Rend les lignes horodatées, pour les diffuser en direct à l'interface."""
    machine.status = "failed"
    machine.winpe_envoye_le = None
    _bail_a_l_envoi.pop(machine.mac, None)
    _record_deploy_event(session, machine, "failed")
    estampillees = [_stamp(l) for l in lignes]
    for l in estampillees:
        _append_log_line(session, machine.mac, machine.deploy_log_run, l)
    session.add(machine)
    return estampillees


async def _diffuser_echec(mac: str, lignes: list[str], webhook_url: str,
                          machine: Optional[Machine]) -> None:
    for l in lignes:
        await manager.broadcast({"mac": mac, "log_line": l})
    await manager.broadcast({"mac": mac, "status": "failed", "deployed_at": None})
    if webhook_url and machine is not None:
        await _send_webhook(webhook_url, machine, "failed")


_MOTIF_DESKTOP = (
    "ECHEC : le PC est reparti sur le Windows de son disque (il a redemandé une "
    "adresse réseau sous le nom « {nom} », alors que WinPE s'annonce MININT-… ou "
    "MINWINPC). WinPE n'a pas démarré, ou s'est arrêté avant d'avoir du réseau.")
_MOTIF_DELAI = (
    "ECHEC : WinPE n'a pas rappelé OSIRIS {minutes} min après son envoi.")
_A_FAIRE_DEMARRAGE = (
    "À faire : relancer UNE fois le PC en PXE et regarder son écran (WinPE affiche "
    "désormais ses erreurs au lieu de redémarrer). « AUCUN RESEAU » sans carte listée "
    "= la carte réseau de ce modèle n'a pas de pilote dans WinPE. Sinon, noter le "
    "modèle exact du PC (étiquette ou BIOS) et prévenir l'équipe OSIRIS. "
    "Rien n'a été modifié sur le disque.")
_A_FAIRE_DELAI = (
    "À faire : regarder l'écran du PC. "
    "(a) Il est sur son ancien Windows → WinPE ne démarre pas sur ce modèle : noter "
    "le modèle et prévenir l'équipe OSIRIS. "
    "(b) Écran « ECHEC : AUCUN RESEAU » → si AUCUNE carte n'est listée, la carte "
    "réseau de ce modèle n'a pas de pilote dans WinPE (noter le modèle, prévenir "
    "l'équipe OSIRIS) ; sinon vérifier câble, prise et VLAN. "
    "(c) Écran noir ou figé → WinPE bloqué au démarrage : photo de l'écran. "
    "Si le PC finit par rappeler, le déploiement reprend tout seul.")


def _rapport_echec_ipxe(clean_mac: str, echec: str, background_tasks: BackgroundTasks) -> None:
    code = echec.strip().lower()
    if not re.fullmatch(r"(0x)?[0-9a-f]{1,16}", code):
        code = ""
    hexa = code[2:] if code.startswith("0x") else code
    detail = (f"erreur iPXE 0x{hexa} — https://ipxe.org/err/{hexa}" if hexa
              else "code d'erreur illisible")
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            return
        if machine.status == "failed" and machine.winpe_envoye_le is None:
            # Déjà signalé (par le DHCP ou un premier rapport) : on ajoute le code.
            ligne = _stamp(f"iPXE confirme : WinPE a refusé de démarrer ({detail}).")
            _append_log_line(session, clean_mac, machine.deploy_log_run, ligne)
            session.commit()
            background_tasks.add_task(manager.broadcast, {"mac": clean_mac, "log_line": ligne})
            return
        lignes = _declarer_echec_winpe(session, machine, [
            f"ECHEC : iPXE n'a pas pu lancer WinPE ({detail}). Le PC affiche le "
            f"message d'échec et attend une touche.",
            _A_FAIRE_DEMARRAGE,
        ])
        webhook = _webhook_org(session, machine)
        session.commit()
        _detacher_lisible(session, machine)
    background_tasks.add_task(_diffuser_echec, clean_mac, lignes, webhook, machine)


def _tour_winpe(maintenant: Optional[datetime] = None) -> list[tuple]:
    """Un passage de surveillance. Rend les échecs déclarés, à diffuser."""
    maintenant = maintenant or _utc_naif()
    declares = []
    with Session(engine) as session:
        attente = session.exec(select(Machine).where(
            Machine.winpe_envoye_le.is_not(None), Machine.status == "deploying")).all()
        for m in attente:
            bail = _lire_bail(m.mac)
            avant = _bail_a_l_envoi.get(m.mac)
            if (bail and avant is not None and bail[0] != avant[0]
                    and not _nom_winpe(bail[1])):
                lignes = [_MOTIF_DESKTOP.format(nom=bail[1]), _A_FAIRE_DEMARRAGE]
            elif maintenant - m.winpe_envoye_le >= WINPE_DELAI_RAPPEL:
                minutes = int(WINPE_DELAI_RAPPEL.total_seconds() // 60)
                lignes = [_MOTIF_DELAI.format(minutes=minutes), _A_FAIRE_DELAI]
            else:
                continue
            estampillees = _declarer_echec_winpe(session, m, lignes)
            declares.append((m.mac, estampillees, _webhook_org(session, m), m))
        # Fiches sorties de l'attente autrement (supprimées, redéployées…) : on oublie.
        en_attente = {m.mac for m in attente}
        for mac in list(_bail_a_l_envoi):
            if mac not in en_attente:
                _bail_a_l_envoi.pop(mac, None)
        session.commit()
        for _, _, _, m in declares:
            _detacher_lisible(session, m)
    return declares


async def _surveiller_winpe() -> None:
    if os.environ.get("OSIRIS_WINPE_SURVEILLANCE", "1") == "0":
        return
    while True:
        try:
            for mac, lignes, webhook, machine in await run_in_threadpool(_tour_winpe):
                await _diffuser_echec(mac, lignes, webhook, machine)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger("osiris.winpe").exception("Surveillance de WinPE en échec")
        await asyncio.sleep(30)


@app.get("/boot")
@limiter.limit("30/minute")
def get_boot_script(request: Request, background_tasks: BackgroundTasks,
                    mac: str | None = None, echec: str | None = None):
    if not mac:
        script = "#!ipxe\n"
        script += f"chain {OSIRIS_BASE_URL}/boot?mac=${{mac}}\n"
        return Response(content=script, media_type="text/plain")

    clean_mac = validate_mac(mac)

    # Rapport d'iPXE : la commande `boot` de WinPE a échoué et lui a rendu la main
    # (cf. _ipxe_boot_winpe). On le consigne et on le dit — c'est tout.
    if echec is not None:
        _rapport_echec_ipxe(clean_mac, echec, background_tasks)
        return Response(content="#!ipxe\n", media_type="text/plain")

    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()

        if not machine:
            # Aucune machine ne porte cette MAC. Avant de rendre la main au disque
            # local, on regarde s'il existe un déploiement en attente identifié par
            # numéro de série : avec un adaptateur USB-Ethernet, la MAC vue ici n'est
            # pas celle de la machine (adaptateur partagé, 'MAC Address Pass Through'),
            # donc l'identification ne peut se faire que plus tard, dans WinPE.
            # Sans risque : si le série ne correspond à rien, le script de secours
            # refuse et ne touche pas au disque.
            pending = session.exec(
                # Windows seulement : ce repli démarre WinPE, qui ne sait installer
                # que Windows.
                select(Machine).where(Machine.status == "pending", Machine.hw_serial != "",
                                      Machine.os == "windows")
            ).first()
            win_img = session.exec(
                select(OsImage)
                .where(OsImage.os == "windows", OsImage.status == "ready")
                .order_by(OsImage.created_at.desc())
            ).first() if pending else None

            if pending and win_img:
                script = "#!ipxe\n"
                script += f"echo [OSIRIS] MAC {clean_mac} inconnue - deploiement en attente detecte\n"
                script += "echo [OSIRIS] Demarrage de WinPE pour identification par numero de serie...\n"
                script += _winpe_chain_lines()
                # Ce return court-circuite le "boot" final du flux normal : il faut donc
                # l'émettre ici. Sans lui, iPXE télécharge tout puis ne démarre rien et
                # rend la main au firmware ("no more network devices" + bip).
                script += "boot\n"
                return Response(content=script, media_type="text/plain")

            script = "#!ipxe\n"
            script += "echo ==================================================\n"
            script += "echo   BIENVENUE SUR OSIRIS RESEAU (LAB LABORATOIRE)   \n"
            script += "echo ==================================================\n"
            script += f"echo [OSIRIS] Machine inconnue (MAC: {clean_mac}).\n"
            script += "echo [OSIRIS] Boot local dans 5 secondes...\n"
            script += "sleep 5\nexit\n"
            return Response(content=script, media_type="text/plain")

        # Mode capture prioritaire — même si déjà déployée, on boot WinPE pour capturer
        if clean_mac in _capture_jobs and _capture_jobs[clean_mac]["status"] == "waiting":
            pass  # on laisse tomber dans le bloc WinPE ci-dessous

        # Machine déjà déployée → boot sur le disque local, pas de réinstall
        elif machine.status == "deployed":
            script = "#!ipxe\n"
            script += f"echo [OSIRIS] {machine.hostname} est deploye - boot local\n"
            script += "exit 1\n"
            return Response(content=script, media_type="text/plain")

        machine.status = "deploying"
        _record_deploy_event(session, machine, "deploying")
        _signaler_tunnel_ferme(session, machine)
        session.add(machine)
        session.commit()

        hostname = machine.hostname
        client   = machine.client
        os_type  = machine.os

    script = "#!ipxe\n"
    script += f"echo [OSIRIS] Configuration trouvee pour {hostname} ({client})\n"

    if os_type == "windows":
        with Session(engine) as img_session:
            win_img = img_session.exec(
                select(OsImage)
                .where(OsImage.os == "windows", OsImage.status == "ready")
                .order_by(OsImage.created_at.desc())
            ).first()
        if win_img:
            script += f"echo [OSIRIS] Chargement WinPE ({win_img.name})...\n"
            options = _options_diagnostic_winpe(clean_mac)
            diagnostic = options is not None
            if diagnostic and "sanboot" in options:
                # Sans wimboot : l'ISO WinPE (la même que pour les VM) montée par
                # iPXE comme un disque HTTP. Départage « wimboot face au firmware »
                # de « ce WinPE ne démarre pas sur ce matériel ». Pas de pilotes
                # réseau injectés : WinPE peut démarrer sans joindre OSIRIS.
                script += (
                    "echo [OSIRIS] MODE DIAGNOSTIC : ISO WinPE sans wimboot (sanboot).\n"
                    "prompt --timeout 30000 [OSIRIS] Touche pour continuer... || echo [OSIRIS] (suite)\n")
                _noter_envoi_winpe(clean_mac, True, sanboot=True)
                script += _ipxe_boot_winpe(
                    clean_mac, f"sanboot --no-describe {OSIRIS_BASE_URL}/static/{WINPE_ISO_NAME}")
                return Response(content=script, media_type="text/plain")
            classique = diagnostic and "classique" in options
            pasapas = diagnostic and "pasapas" in options
            script += _winpe_chain_lines(diagnostic, classique, pasapas)
            _noter_envoi_winpe(clean_mac, diagnostic, classique, pasapas=pasapas)
            # Retour anticipé : le `boot` générique de fin rendait la main au firmware
            # en cas d'échec, et le PC repartait sur son disque sans rien dire.
            script += _ipxe_boot_winpe(clean_mac)
            return Response(content=script, media_type="text/plain")
        else:
            script += "echo [OSIRIS] Aucune image Windows disponible - boot local\n"
            script += "exit\n"
            with Session(engine) as s:
                _append_log_line(s, clean_mac, _current_run(s, clean_mac), _stamp(
                    "ECHEC : aucune image Windows prête dans OSIRIS (onglet Images) — "
                    "le PC est reparti sur son disque, rien n'a été touché."))
                s.commit()
    elif os_type == "ubuntu":
        with Session(engine) as img_session:
            active_img = img_session.exec(
                select(OsImage)
                .where(OsImage.os == "ubuntu", OsImage.status == "ready")
                .order_by(OsImage.created_at.desc())
            ).first()
        script += _ubuntu_ipxe_lignes(active_img, clean_mac)
        if not active_img:
            # La fiche vient de passer « deploying » : rien ne s'installera, elle
            # resterait bloquée. Elle repart en attente, prête pour un nouvel
            # essai dès qu'une image sera là.
            with Session(engine) as s:
                m = s.exec(select(Machine).where(Machine.mac == clean_mac)).first()
                if m and m.status == "deploying":
                    m.status = "pending"
                    s.add(m)
                    s.commit()
            return Response(content=script, media_type="text/plain")
    elif os_type == "debian":
        script += "echo [OSIRIS] Chargement Debian Installer...\n"
        script += f"kernel {OSIRIS_BASE_URL}/static/debian-12/linux auto=true priority=critical "
        script += f"hostname={hostname} "
        script += f"url={OSIRIS_BASE_URL}/preseed/{clean_mac} "
        script += f"locale=fr_FR.UTF-8 keymap=fr\n"
        script += f"initrd {OSIRIS_BASE_URL}/static/debian-12/initrd.gz\n"

    script += "boot\n"
    return Response(content=script, media_type="text/plain")


# ── Unattend Windows ───────────────────────────────────────────────────────────

@app.get("/unattend.xml")
def get_unattend_xml(mac: str):
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            return Response(
                content="<?xml version='1.0' encoding='utf-8'?><error>Machine inconnue</error>",
                media_type="application/xml", status_code=404,
            )
        _exiger_fenetre_de_deploiement(session, machine)
        profile = _resolve_profile(session, machine)
        profile_ctx = _profile_for_template(profile, session)
        admin_password = _mot_de_passe_installation_machine(session, machine)

    content = jinja_env.get_template("unattend.xml.j2").render(
        hostname=escape(machine.hostname),
        client=escape(machine.client),
        ou=escape(machine.ou or ""),
        profile=profile_ctx,
        win_timezone=escape(_win_timezone(profile_ctx["timezone"])),
        admin_password=admin_password,
    )
    return Response(content=content, media_type="application/xml")


# ── Cloud-init Ubuntu ──────────────────────────────────────────────────────────

@app.get("/cloud-init/{mac}/meta-data")
def get_meta_data(mac: str):
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
    if not machine:
        raise HTTPException(status_code=404, detail="Machine inconnue")
    return Response(
        content=f"instance-id: osiris-{clean_mac}\nlocal-hostname: {machine.hostname}\n",
        media_type="text/plain",
    )


@app.get("/cloud-init/{mac}/vendor-data")
def get_vendor_data(mac: str):
    """Vide, mais PRÉSENT. Le cloud-init de l'installateur Ubuntu 26.04 réessaie
    sur 404 : 11 tentatives et plusieurs minutes perdues à chaque déploiement
    (banc, 23/11) avant d'abandonner. Rien à y mettre : tout est dans user-data."""
    validate_mac(mac)
    return Response(content="", media_type="text/plain")


def _chiffrer_poste_linux(profile: Profile, machine: Machine) -> bool:
    """Un PC physique de collaborateur dont le profil demande le chiffrement.
    Jamais une VM : son disque vit chez l'hyperviseur, et personne n'y
    taperait de PIN au démarrage."""
    return (profile.machine_type != "server" and not machine.hypervisor_id
            and bool(profile.enable_bitlocker))


@app.get("/cloud-init/{mac}/user-data")
def get_user_data(mac: str):
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine or not machine.password_hash:
            raise HTTPException(status_code=404, detail="Machine inconnue ou non configurée")
        _exiger_fenetre_de_deploiement(session, machine)
        profile = _resolve_profile(session, machine)

    valider_hostname(machine.hostname)
    packages = [p.strip() for p in profile.extra_packages.split(",") if p.strip()]
    content = jinja_env.get_template("user-data.j2").render(
        machine=machine,
        profile=profile,
        # Poste physique : disque chiffré si le profil le demande (même réglage
        # que BitLocker). La phrase provisoire change à chaque rendu et n'est
        # gardée nulle part : le premier démarrage l'efface du disque.
        chiffrer=_chiffrer_poste_linux(profile, machine),
        cle_provisoire=secrets.token_urlsafe(32),
        ssh_pubkey=SSH_PUBKEY,
        packages=packages,
        mac=clean_mac,
        osiris_url=OSIRIS_BASE_URL,
        status_url=f"{OSIRIS_BASE_URL}/machines/{clean_mac}/status",
    )
    return Response(content=content, media_type="text/plain")


def _osiris_url_for(session: Session, machine: Machine) -> str:
    """
    Adresse d'OSIRIS à graver dans les scripts de CETTE machine.

    Une VM déployée sur un autre site ne voit pas forcément OSIRIS à la même
    adresse que celles du réseau de déploiement. L'hyperviseur peut donc porter
    sa propre URL de rappel ; sans elle, on garde la globale.
    """
    if machine.hypervisor_id:
        h = session.get(Hypervisor, machine.hypervisor_id)
        if h and h.callback_url:
            return h.callback_url.rstrip("/")
    return OSIRIS_BASE_URL


TV_PAQUET_LINUX = "teamviewer-host"

# ── Inventaire GLPI ────────────────────────────────────────────────────────────
# L'agent GLPI est posé d'office sur chaque POSTE (Windows et Ubuntu), pour
# l'inventaire matériel exigé par la 27001 ; l'étiquette de l'organisation le
# range dans la bonne entité GLPI. Adresse du serveur : une seule, réglée dans
# l'interface (sinon GLPI_SERVER_URL du .env) ; vide = aucun agent posé.
GLPI_AGENT_VERSION = "1.21"
GLPI_PAQUET_LINUX = "glpi-agent"
_GLPI_ETIQUETTE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


def _glpi_serveur() -> str:
    url = reglages.valeur("GLPI_SERVER_URL")
    # Gravée dans des scripts root et un appel msiexec : rien qui puisse en sortir.
    # L'interface refuse déjà le reste ; le .env, lui, n'est vérifié qu'ici.
    return url if reglages.URL_GLPI.fullmatch(url) else ""


def normaliser_etiquette_glpi(valeur: str) -> str:
    """Étiquette GLPI saisie dans l'interface : minuscules, chiffres, tirets.
    GLPI compare telle quelle ; on refuse plutôt que corriger en silence."""
    v = (valeur or "").strip()
    if v and not _GLPI_ETIQUETTE.fullmatch(v):
        raise ValueError("Étiquette GLPI : minuscules, chiffres et tirets seulement (ex. « pleiade »), "
                         "exactement celle de l'entité dans GLPI.")
    return v


def _glpi_context(org: Optional["Organization"], poste: bool,
                  profile: Optional["Profile"] = None) -> Optional[dict]:
    """L'agent GLPI à poser, ou None. Postes seulement : les serveurs sont
    inventoriés par ailleurs (par l'outil d'inventaire, à partir de la supervision).

    L'étiquette du PROFIL l'emporte sur celle de l'organisation : un même
    domaine peut couvrir deux entités GLPI (Orion Nord et Orion Sud)."""
    serveur = _glpi_serveur()
    if not (poste and serveur):
        return None
    tag = (getattr(profile, "glpi_tag", "") or "") or (org.glpi_tag if org else "") or ""
    return {"server": serveur, "tag": tag, "version": GLPI_AGENT_VERSION}


def _teamviewer_linux(hostname: str, profile_ctx: dict, linux_apps: list,
                      affectation: str) -> Optional[dict]:
    """Ce que le premier démarrage Linux fait de TeamViewer, ou None : rien.

    TeamViewer est posé si le profil coche l'application (comme sous Windows) ou,
    pour les profils d'avant, s'il porte un suffixe de mot de passe. Ensuite UNE
    façon d'y accéder : l'ID d'affectation de l'organisation s'il existe — le poste
    s'inscrit seul dans le compte TeamViewer du client, sans mot de passe — sinon
    le mot de passe « NOM + suffixe ». Jamais les deux : un mot de passe commun
    resterait une porte d'entrée que l'affectation rend inutile.
    """
    catalogue = any(getattr(a, "apt_package", "") == TV_PAQUET_LINUX for a in linux_apps)
    suffixe = profile_ctx.get("tv_suffix", "") or ""
    if not (catalogue or suffixe):
        return None
    return {
        # Déjà installé par le catalogue (.deb de l'éditeur) sinon installé ici.
        "installer": not catalogue,
        "affectation": affectation,
        "mdp": "" if affectation else (f"{hostname.upper()}{suffixe}" if suffixe else ""),
    }


def _firstboot_linux_content(*, hostname: str, mac: str, ou: str, profile_ctx: dict,
                             linux_apps: list, zabbix: Optional[dict],
                             osiris_url: str, post_script: str = "",
                             ip_attendue: str = "", disques: Optional[list] = None,
                             compte: Optional[dict] = None, jeton: str = "",
                             root_gb: Optional[int] = None,
                             swap_gb: int = SWAP_GB_DEFAUT,
                             hyperviseur: Optional[Hypervisor] = None,
                             poste_physique: bool = False,
                             chiffrer: bool = False,
                             tv_affectation: str = "",
                             glpi: Optional[dict] = None) -> str:
    """Le script de premier démarrage Linux, rendu à partir d'un contexte explicite.

    Volontairement sans accès à la base : le script est aussi embarqué dans le
    cloud-init AU MOMENT de la création de la VM, et sur vSphere la MAC définitive
    n'est connue qu'une fois le clone fait — la fiche machine porte encore la MAC
    provisoire à cet instant. Passer par une recherche en base rendrait donc le
    rendu impossible précisément là où on en a besoin.
    """
    valider_hostname(hostname)   # jamais un nom non contrôlé dans un script root
    if glpi:
        # Posé d'office avec l'étiquette : l'application du catalogue, elle,
        # enverrait un premier inventaire SANS étiquette, et GLPI rangerait la
        # machine dans l'entité par défaut pour de bon (une fiche existante
        # ne change pas d'entité).
        linux_apps = [a for a in linux_apps if getattr(a, "apt_package", "") != GLPI_PAQUET_LINUX]
    script = jinja_env.get_template("firstboot-ubuntu.sh.j2").render(
        machine={"hostname": hostname, "mac": mac, "ou": ou,
                 "post_script": post_script},
        profile=profile_ctx,
        teamviewer=_teamviewer_linux(hostname, profile_ctx, linux_apps, tv_affectation),
        linux_apps=linux_apps,
        zabbix=zabbix,
        # La liste de la FICHE. `None` = fiche antérieure à la liste : le profil
        # fait encore foi, avec l'ancien disque unique sur /data.
        disques=(disques if disques is not None else valider_disques(
            [], profile_ctx.get("vm_data_disk_gb", 0) or 0)),
        compte=compte,
        jeton=jeton,
        osiris_ip=_osiris_ip(),
        # Variable propre, et NON `machine.ip_cidr` : `machine` est un dict
        # volontairement etroit, et Jinja rend `Undefined` — donc faux — pour une
        # cle absente, sans rien dire. Un `{% if machine.ip_cidr %}` ecrit ici ne
        # leve aucune erreur : il ne s'execute simplement jamais.
        ip_attendue=(ip_attendue or "").split("/")[0].strip(),
        osiris_url=osiris_url,
        # Partitionnement LVM du gabarit (cf. disques.py / formulaire VM) : nom du
        # groupe a detecter, taille de « / » a atteindre, taille du swap — celles
        # de la fiche. `root_gb` a None = machine hors decoupage LVM : on n'impose
        # pas de taille a « / » (on agrandit juste la partition au disque).
        partition_vg=VG_NOM,
        root_gb=root_gb,
        swap_gb=swap_gb,
        compte_gabarit=COMPTE_GABARIT,
        # Acces SSH du SITE (cf. `Hypervisor.ssh_root_keys`) : vides hors VM.
        cles_root_site=(hyperviseur.ssh_root_keys or "").strip() if hyperviseur else "",
        mdp_ssh_site=bool(hyperviseur and hyperviseur.ssh_password_login),
        # Durcissement d'un PC de collaborateur (ClamAV, pare-feu fermé en entrée).
        # Jamais pour une VM : le pare-feu y couperait le SSH, seul accès possible.
        poste_physique=poste_physique,
        # Le disque a été chiffré à l'installation (même décision que user-data) :
        # le lier à la puce TPM et effacer la phrase provisoire.
        chiffrer=chiffrer,
        glpi=glpi,
    )
    # « Etape 3/9 » : le total est celui des etapes REELLEMENT rendues pour cette
    # machine (selon profil, poste ou VM...). Compte ici plutot que tenu a la
    # main : il ne peut pas deriver quand on ajoute ou retire une etape.
    total = len(re.findall(r"^_etape ", script, flags=re.MULTILINE))
    return script.replace("__OSIRIS_ETAPES_TOTAL__", str(total))


def _render_linux_firstboot(mac: str, jeton: Optional[str] = None) -> Response:
    """Rend le script de premier démarrage Linux (Ubuntu et Debian partagent apt-get)."""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine inconnue")
        _exiger_fenetre_de_deploiement(session, machine)
        jeton_script = _jeton_pour_script(session, machine, jeton, "firstboot-linux")
        profile = _resolve_profile(session, machine)
        app_id_list = [int(i) for i in (profile.app_ids or "").split(",") if i.strip().isdigit()]
        linux_apps = session.exec(select(Application).where(Application.id.in_(app_id_list), Application.apt_package != "")).all() if app_id_list else []
        org = session.get(Organization, machine.organization_id) if machine.organization_id else None
        hyperviseur = session.get(Hypervisor, machine.hypervisor_id) if machine.hypervisor_id else None
        profile_ctx = _profile_for_template(profile, session)
        osiris_url = _osiris_url_for(session, machine)
        zabbix = _zabbix_context(machine, org, hyperviseur)
    content = _firstboot_linux_content(
        hostname=machine.hostname, mac=machine.mac, ou=machine.ou,
        profile_ctx=profile_ctx, linux_apps=list(linux_apps),
        zabbix=zabbix, osiris_url=osiris_url,
        post_script=machine.post_script or "",
        ip_attendue=machine.ip_cidr or "",
        disques=disques_de(machine.disques) if machine.disques else None,
        compte=json.loads(machine.compte) if machine.compte else None,
        jeton=jeton_script,
        root_gb=machine.root_gb,
        swap_gb=machine.swap_gb or SWAP_GB_DEFAUT,
        hyperviseur=hyperviseur,
        poste_physique=(profile.machine_type != "server" and not machine.hypervisor_id),
        chiffrer=_chiffrer_poste_linux(profile, machine),
        # Pas transmis aux VM : leur script voyage dans le cloud-init, stocké sur
        # l'hyperviseur ; une VM garde le mot de passe du profil si elle en a un.
        tv_affectation=decrypt(org.teamviewer_assignment) if org and org.teamviewer_assignment else "",
        glpi=_glpi_context(org, profile.machine_type != "server" and not machine.hypervisor_id, profile),
    )
    return Response(content=content, media_type="text/plain")


def _zabbix_context(machine: Machine, org: Optional[Organization],
                   hyperviseur: Optional[Hypervisor] = None) -> Optional[dict]:
    """
    Paramètres de l'agent Zabbix pour cette machine, ou None s'il ne faut pas l'installer.

    Deux conditions : la machine est cochée « supervisée » ET un collecteur est
    connu. Sans adresse à qui parler, on n'installe rien plutôt qu'un agent muet.

    **L'hyperviseur l'emporte sur l'organisation**, parce que le collecteur dépend
    de l'endroit où la machine TOURNE, pas de son propriétaire : chaque site a son
    propre relais, et une VM doit parler à celui de son site quel que soit le client
    à qui elle appartient. Ce n'est pas une préférence d'architecture, cela se paie
    en pare-feu — un collecteur distant fait traverser tous les filtres du trajet,
    et il suffit qu'une autorisation manque sur l'un d'eux pour que la supervision
    se taise sans que rien ne le signale. Le collecteur du site, lui, est presque
    toujours un voisin du même sous-réseau : aucune règle à écrire.

    L'organisation reste le défaut. C'est le seul champ dont dispose une machine
    physique, qui n'a pas d'hyperviseur.
    """
    collecteur = ((hyperviseur.zabbix_server if hyperviseur else "") or
                  (org.zabbix_server if org else "")).strip()
    if not machine.supervised or not collecteur:
        return None
    return {
        "server": collecteur,
        "hostname": machine.hostname,
        # Lu par l'action d'auto-enregistrement côté Zabbix pour ranger l'hôte
        # dans le bon groupe / modèle sans avoir à le créer à la main.
        "metadata": f"osiris linux {org.slug if org else ''}".strip(),
        # Un agent plus ancien que le serveur se tait sans rien dire : les tests
        # « service actif » et « 10051 joignable » restent verts (constaté le
        # 22/10 après le passage 6 → 8). Le firstboot compare donc les deux.
        "serveur_major": zabbix.version_majeure_serveur(),
    }


def _zabbix_register_machine(mac: str) -> None:
    """Tâche de fond : (re)crée l'hôte de la machine dans Zabbix quand elle est
    déployée — même logique de collecteur que `_zabbix_context` (l'hyperviseur
    l'emporte sur l'organisation). No-op si Zabbix n'est pas configuré, la machine
    non supervisée, ou sans collecteur connu.

    L'agent finit de toute façon par se signaler ; ceci ne fait qu'ANTICIPER la
    création de l'hôte et lui poser le BON proxy + un inventaire, sans dépendre
    d'une action d'auto-enregistrement côté Zabbix ni d'un réglage à la main.
    """
    if not zabbix.zabbix_configure():
        return
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == mac)).first()
        if not machine or not machine.supervised:
            return
        org = session.get(Organization, machine.organization_id) if machine.organization_id else None
        hyperviseur = (session.get(Hypervisor, machine.hypervisor_id)
                       if machine.hypervisor_id else None)
        collecteur = ((hyperviseur.zabbix_server if hyperviseur else "") or
                      (org.zabbix_server if org else "")).strip()
        if not collecteur:
            return
        hostname = machine.hostname
        result = zabbix.register_deployed_host(
            hostname=hostname,
            os_type=machine.os,
            collector=collecteur,
            org_name=org.name if org else "",
            hw_model=machine.hw_model,
            ip=(machine.ip_cidr or "").split("/")[0],
        )
    _hv_log.info("Zabbix : hôte %s → %s", hostname, result)


@app.get("/bootstrap/linux")
def get_linux_bootstrap():
    """
    Installateur du mécanisme d'amorçage générique, à passer une fois dans la VM
    qui servira de template : `curl -sf <osiris>/bootstrap/linux | bash`.

    Pas d'authentification, et c'est volontaire : le script ne contient aucun
    secret — l'adresse d'OSIRIS et rien d'autre. Toute la configuration reste
    servie par les routes /firstboot-*, qui exigent de connaître une MAC déjà
    enregistrée. C'est ce qui permet de ne stocker aucun identifiant dans le
    template, contrairement à un compte Proxmox dédié.
    """
    # L'agent gravé parle à OSIRIS en HTTPS dès qu'une adresse HTTPS est configurée,
    # nom épinglé sur l'IP. L'installation, elle, se lance depuis l'adresse de base.
    content = jinja_env.get_template("bootstrap-linux.sh.j2").render(
        osiris_url=_url_https() or OSIRIS_BASE_URL,
        osiris_ip=_osiris_ip() if _url_https() else "",
        url_installation=OSIRIS_BASE_URL,
        empreinte=_empreinte_agent("linux"),
        vg=VG_NOM,
    )
    return Response(content=content, media_type="text/plain")


@app.get("/bootstrap/windows")
def get_windows_bootstrap():
    """
    Pendant Windows de `/bootstrap/linux` : installateur à passer une fois dans la
    VM qui servira de template, avant le sysprep.

        irm <osiris>/bootstrap/windows | iex
        & ([scriptblock]::Create((irm <osiris>/bootstrap/windows))) -Seal

    Même raison qu'en Linux de ne pas authentifier : le script ne contient que
    l'adresse d'OSIRIS. Tout ce qui est propre à une machine reste derrière
    /firstboot-windows/{mac}, qui exige une MAC déjà enregistrée.

    Là où Linux pose une unité systemd, Windows s'appuie sur l'ouverture de
    session automatique du fichier de réponses : le firstboot d'OSIRIS a besoin
    d'une session `osiris-admin` (il y configure TeamViewer, y planifie la
    suppression de son propre compte), pas d'un contexte SYSTEM.
    """
    content = jinja_env.get_template("bootstrap-windows.ps1.j2").render(
        osiris_url=OSIRIS_BASE_URL,
        empreinte=_empreinte_agent("windows"),
    )
    return Response(content=content, media_type="text/plain")


_GABARIT_AMORCAGE = {"linux": "bootstrap-linux.sh.j2", "windows": "bootstrap-windows.ps1.j2"}


def _empreinte_agent(os_: str) -> str:
    """Empreinte du script d'amorçage — donc de l'agent qu'il grave dans un gabarit.

    Calculée sur le SOURCE, pas sur le rendu : le rendu contient l'adresse
    d'OSIRIS, qui peut différer d'un hyperviseur à l'autre sans que l'agent change.
    Un gabarit dont l'empreinte diffère de celle-ci porte un agent périmé : chaque
    correctif de l'agent exige un rescellement, et rien ne le signalait.
    """
    fichier = _GABARIT_AMORCAGE.get(os_)
    if not fichier:
        return ""
    chemin = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates", fichier)
    with open(chemin, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]


_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _variantes_uuid(uuid: str) -> set[str]:
    """L'UUID tel que la VM le lit, et sa forme aux trois premiers champs inversés.

    SMBIOS stocke ces trois champs en petit-boutiste depuis la version 2.6, mais
    un BIOS plus ancien — celui d'une VM VMware en matériel ancien — les présente
    dans l'autre ordre. Selon la version, l'UUID lu DANS la VM et celui que
    l'hyperviseur publie ne se ressemblent donc pas octet pour octet : comparer
    les deux formes évite de déclarer inconnu un gabarit bien scellé.
    """
    u = (uuid or "").strip().lower()
    if not _UUID_RE.match(u):
        return set()
    a, b, c, d, e = u.split("-")
    inverse = lambda x: "".join(reversed([x[i:i + 2] for i in range(0, len(x), 2)]))
    return {u, f"{inverse(a)}-{inverse(b)}-{inverse(c)}-{d}-{e}"}


class ScellementBody(SQLModel):
    uuid: str
    empreinte: str = ""
    os: str = ""
    nom: str = ""
    # Le groupe LVM du gabarit, constaté sur le disque au scellement
    lvm: bool = False


@app.post("/bootstrap/sealed", status_code=204)
@limiter.limit("10/minute")
def enregistrer_scellement(request: Request, body: ScellementBody):
    """Le script de scellement annonce le gabarit qu'il vient de préparer.

    Sans authentification, comme tout /bootstrap : la VM qu'on scelle ne porte
    aucun secret, et c'est voulu. Le risque d'un faux enregistrement est borné —
    il ne fait que proposer un modèle dans une liste ; il ne donne accès à rien.
    """
    uuid = (body.uuid or "").strip().lower()
    if not _UUID_RE.match(uuid):
        raise HTTPException(status_code=400, detail="UUID SMBIOS invalide")
    if body.os not in ("linux", "windows"):
        raise HTTPException(status_code=400, detail="os attendu : linux ou windows")
    with Session(engine) as session:
        g = session.exec(select(GabaritOsiris).where(GabaritOsiris.uuid == uuid)).first() \
            or GabaritOsiris(uuid=uuid)
        g.empreinte = (body.empreinte or "")[:64]
        g.os = body.os
        g.nom = (body.nom or "")[:128]
        # Le disque fait foi : un rescellement sans groupe retire une déclaration
        # manuelle devenue fausse, et le formulaire cesse de découper en LVM.
        g.lvm = body.lvm if body.os == "linux" else False
        g.scelle_le = datetime.now(timezone.utc)
        session.add(g)
        session.commit()
    return Response(status_code=204)


_DISTRIBUTIONS = ("ubuntu", "debian")


def _distribution_gabarit(modele: dict) -> str:
    """La distribution d'un gabarit — « ubuntu », « debian », « windows » — ou « ».

    Choisir Ubuntu et se voir proposer un gabarit Debian à égalité obligeait à
    savoir lequel prendre : le tri ne connaissait que la famille. Or rien ne
    déclare la distribution partout : le scellement ne note que « linux »,
    Proxmox que « l26 ». Deux sources, dans l'ordre :
    - le type d'invité vSphere (`ubuntu64Guest`, `debian11_64Guest`) ;
    - le nom du gabarit, que l'administrateur a écrit pour dire ce qu'il
      contient — le seul indice sur Proxmox.
    Ne rien trouver rend « » : le formulaire le propose alors sans le classer,
    plutôt que de le cacher à tort."""
    if modele.get("famille") == "windows":
        return "windows"
    for source in (modele.get("guest_id") or "", modele.get("name") or ""):
        for d in _DISTRIBUTIONS:
            if re.search(rf"(?<![a-z]){d}", source.lower()):
                return d
    return ""


def _annoter_gabarits(modeles: list[dict]) -> list[dict]:
    """Ajoute à chaque modèle ce qu'OSIRIS en sait : `osiris` = None s'il ne porte
    pas l'agent, sinon son état — « a_jour », « perime » ou « inconnu » (marqué à
    la main, sans empreinte) ; et sa `distribution`."""
    for m in modeles:
        m["distribution"] = _distribution_gabarit(m)
    with Session(engine) as session:
        connus = session.exec(select(GabaritOsiris)).all()
    index: dict[str, GabaritOsiris] = {}
    for g in connus:
        for v in _variantes_uuid(g.uuid):
            index[v] = g
    for m in modeles:
        g = index.get((m.get("uuid") or "").strip().lower())
        if not g:
            m["osiris"] = None
            continue
        if not g.empreinte:
            etat = "inconnu"
        else:
            etat = "a_jour" if g.empreinte == _empreinte_agent(g.os) else "perime"
        m["osiris"] = {"etat": etat, "os": g.os, "lvm": bool(g.lvm),
                       "scelle_le": g.scelle_le.isoformat() if g.scelle_le else None}
    return modeles


CLE_PRODUIT_RE = re.compile(r"^[A-Za-z0-9]{5}(-[A-Za-z0-9]{5}){4}$")


def valider_cle_produit(cle: str) -> str:
    """Une clé de produit Windows, ou rien du tout.

    Le format est vérifié plutôt que simplement échappé : cette chaîne finit
    dans un fichier de réponses gravé pour TOUS les clones d'un gabarit, et une
    valeur fantaisiste n'y produirait pas d'erreur — elle ferait échouer la
    passe `specialize` en silence, des semaines plus tard, sur chaque clone.
    """
    cle = (cle or "").strip().upper()
    if not cle:
        return ""
    if not CLE_PRODUIT_RE.match(cle):
        raise HTTPException(
            status_code=400,
            detail="Clé de produit attendue au format XXXXX-XXXXX-XXXXX-XXXXX-XXXXX",
        )
    return cle


@app.get("/bootstrap/windows/unattend.xml")
def get_windows_sysprep_unattend(locale: str = "fr-FR",
                                 timezone: str = "Romance Standard Time",
                                 product_key: str = ""):
    """
    Fichier de réponses GÉNÉRIQUE, celui que sysprep applique pour sceller un
    template. À ne pas confondre avec `/unattend.xml?mac=…`, rendu POUR UNE
    machine et gravé par WinPE au moment du déploiement.

    Il ne contient rien qui distingue un clone d'un autre — pas même un
    `<ComputerName>`, que le firstboot d'OSIRIS pose ensuite. Le mot de passe
    d'`osiris-admin` n'est pas un secret durable : le compte est supprimé en fin
    de premier démarrage, une fois LAPS en place.

    `product_key` est OPTIONNEL et le reste : un gabarit sert plusieurs clients,
    chacun avec sa licence, saisie après coup. Sans clé, le rendu supprime la
    page « entrez votre clé » de l'OOBE et Windows démarre non activé — sinon un
    support sous licence l'y arrête et le clone n'amorce jamais.
    ⚠️ Fournie, elle transite en clair dans l'URL et se retrouve donc dans les
    journaux d'accès : ne le faire que pour une clé publique (KMS client setup
    key), jamais pour une MAK.
    """
    content = jinja_env.get_template("unattend-sysprep.xml.j2").render(
        locale=locale.replace("_", "-")[:5],
        win_timezone=timezone,
        # Propre à CE gabarit, jamais conservé : chaque clone le remplace par son
        # mot de passe LAPS au premier démarrage.
        admin_password=_mot_de_passe_installation(),
        product_key=valider_cle_produit(product_key),
    )
    return Response(content=content, media_type="application/xml")


@app.get("/firstboot-linux/{mac}")
def get_linux_firstboot(mac: str, jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """
    Point d'entrée générique du premier démarrage Linux — celui qu'appelle le
    mécanisme d'amorçage cuit dans les templates de VM, qui ignore la distribution.
    """
    return _render_linux_firstboot(mac, jeton)


@app.get("/firstboot-ubuntu/{mac}")
def get_ubuntu_firstboot(mac: str, jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """Script bash généré à la volée, exécuté au premier démarrage Ubuntu via systemd oneshot."""
    return _render_linux_firstboot(mac, jeton)


@app.get("/preseed/{mac}")
def get_preseed(mac: str):
    """Fichier preseed Debian généré à la volée pour l'installation automatique."""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine or not machine.password_hash:
            raise HTTPException(status_code=404, detail="Machine inconnue ou non configurée")
        _exiger_fenetre_de_deploiement(session, machine)
        profile = _resolve_profile(session, machine)
    valider_hostname(machine.hostname)
    packages = [p.strip() for p in (profile.extra_packages or "").split(",") if p.strip()]
    content = jinja_env.get_template("preseed.cfg.j2").render(
        machine=machine,
        profile=_profile_for_template(profile, session),
        packages=packages,
        mac=clean_mac,
        osiris_url=OSIRIS_BASE_URL,
        status_url=f"{OSIRIS_BASE_URL}/machines/{clean_mac}/status",
    )
    return Response(content=content, media_type="text/plain")


@app.get("/preseed/gabarit/debian")
def get_preseed_gabarit_debian():
    """Preseed pour CONSTRUIRE le gabarit Debian LVM (VG « osiris »), pas pour
    déployer une machine : partitionnement EFI + /boot + VG « osiris » (LV root
    minimal + espace libre), paquets de l'agent gravés, aucun rappel par MAC.

    Le mot de passe d'installation est ALÉATOIRE et régénéré à chaque appel, jamais
    stocké : rien de connu n'est servi, et le scellement rote de toute façon les
    secrets. Servi sous /preseed/ (déjà en clair côté frontal) car l'installeur
    Debian le récupère en HTTP, sans magasin de certificats."""
    password_hash = sha512_crypt.using(rounds=100000).hash(secrets.token_urlsafe(24))
    content = jinja_env.get_template("preseed-gabarit-debian.cfg.j2").render(
        password_hash=password_hash,
        compte_gabarit=COMPTE_GABARIT,
    )
    return Response(content=content, media_type="text/plain")


@app.get("/firstboot-debian/{mac}")
def get_debian_firstboot(mac: str, jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """Réutilise le template Ubuntu — apt-get est identique sur Debian."""
    return _render_linux_firstboot(mac, jeton)


@app.get("/firstboot-windows/{mac}")
def get_windows_firstboot(mac: str):
    """Script PowerShell généré à la volée, exécuté au 1er démarrage Windows via unattend FirstLogonCommands."""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine inconnue")
        _exiger_fenetre_de_deploiement(session, machine)
        profile = _resolve_profile(session, machine)
        app_id_list = [int(i) for i in (profile.app_ids or "").split(",") if i.strip().isdigit()]
        # Apps Windows : winget OU installeur custom (MSI/EXE heberge, ex: WithSecure)
        win_apps = session.exec(select(Application).where(
            Application.id.in_(app_id_list),
            (Application.winget_id != "") | (Application.installer_file != ""),
        )).all() if app_id_list else []
        # Reglages materiel imposes par le client (mot de passe BIOS, convention MAC).
        # Portes par l'organisation : ils ne dependent ni du profil ni du domaine AD.
        org = session.get(Organization, machine.organization_id) if machine.organization_id else None
        bios_password = decrypt(org.bios_password or "") if org else ""
        tv_affectation = decrypt(org.teamviewer_assignment) if org and org.teamviewer_assignment else ""
        glpi = _glpi_context(org, profile.machine_type != "server", profile)
        forced_mac = mac_from_hostname(machine.hostname, org.mac_prefix) if org else ""
        # Licences : la clé de l'organisation remplace les marqueurs. Une application
        # refusée n'est PAS installée (jamais sous la licence d'un autre client) ; le
        # script le dit dans le journal et le contrôle de présence échoue.
        cle_ws = decrypt(org.withsecure_voucher) if org and org.withsecure_voucher else ""
        # Le profil de déploiement peut choisir une autre politique WithSecure
        # (ex. Direction) ; la clé reste celle de l'organisation.
        profil_ws = profile.withsecure_profile_id or (org.withsecure_profile_id if org else "")
        apps_refusees, apps_retenues = [], []
        for a in win_apps:
            raison = licences.refus(a, cle_ws, profil_ws, org.name if org else "")
            if raison:
                apps_refusees.append({"name": a.name, "raison": raison})
            else:
                apps_retenues.append(SimpleNamespace(**{
                    **a.model_dump(), "install_args": licences.args_installation(a, cle_ws, profil_ws)}))
        win_apps = apps_retenues
    profile_ctx = _profile_for_template(profile, session)
    tv_suffix = profile_ctx.get("tv_suffix", "")
    valider_hostname(machine.hostname)
    tv_password = f"{machine.hostname.upper()}{tv_suffix}" if tv_suffix else ""
    content = jinja_env.get_template("firstboot-windows.ps1.j2").render(
        machine=machine,
        profile=profile_ctx,
        tv_password=tv_password,
        win_apps=list(win_apps),
        apps_refusees=apps_refusees,
        osiris_url=OSIRIS_BASE_URL,
        osiris_ip=OSIRIS_IP,
        bios_password=bios_password,
        forced_mac=forced_mac,
        tv_affectation=tv_affectation,
        glpi=glpi,
    )
    return Response(content=content, media_type="text/plain")


# ── CRUD machines ──────────────────────────────────────────────────────────────

@app.post("/machines", status_code=201)
def create_machine(machine: Machine, current_user: User = Depends(get_current_user)):
    clean_mac = validate_mac(machine.mac)
    machine.mac = clean_mac
    machine.hostname = valider_hostname(machine.hostname, machine.os)
    machine.client = valider_texte_libre(machine.client, "Client")
    machine.ou = valider_texte_libre(machine.ou or "", "OU")
    # MAC de l'adaptateur : facultative. Une chaîne vide vaut "pas de dongle" (None),
    # sinon on normalise comme la MAC du PC.
    raw_deploy_mac = (machine.deploy_mac or "").strip()
    machine.deploy_mac = validate_mac(raw_deploy_mac) if raw_deploy_mac else None
    if machine.deploy_mac == clean_mac:
        raise HTTPException(
            status_code=400, detail="L'adaptateur ne peut pas avoir la même MAC que le PC"
        )

    plaintext_password = secrets.token_urlsafe(16)
    machine.password_hash = sha512_crypt.using(rounds=100000).hash(plaintext_password)

    with Session(engine) as session:
        if session.exec(select(Machine).where(Machine.mac == clean_mac)).first():
            raise HTTPException(status_code=400, detail="Cette adresse MAC est déjà enregistrée.")
        if machine.deploy_mac:
            holder = session.exec(
                select(Machine).where(Machine.deploy_mac == machine.deploy_mac)
            ).first()
            if holder:
                raise HTTPException(
                    status_code=409,
                    detail=f"Adaptateur déjà affecté à {holder.hostname} ({holder.mac}) "
                           f"— le libérer d'abord",
                )
        _exiger_licences(session, machine.os, _resolve_profile(session, machine),
                         machine.organization_id)
        session.add(machine)
        _log(session, current_user, "create_machine", target_mac=clean_mac,
             details={"hostname": machine.hostname, "client": machine.client, "os": machine.os})
        session.commit()
        session.refresh(machine)

    return {
        "id": machine.id, "mac": machine.mac, "deploy_mac": machine.deploy_mac,
        "client": machine.client,
        "os": machine.os, "hostname": machine.hostname, "ou": machine.ou,
        "status": machine.status, "organization_id": machine.organization_id,
        "profile_id": machine.profile_id, "supervised": machine.supervised,
        "password": plaintext_password,
    }


@app.post("/webhooks/new-machine", status_code=200)
def webhook_new_machine(data: WebhookNewMachine, current_user: User = Depends(get_current_user)):
    """
    Endpoint simplifié pour pré-enregistrer une machine depuis un outil externe.
    Idempotent : si la MAC existe déjà, retourne la machine existante sans erreur.
    Champs requis : mac. Tout le reste est optionnel avec des valeurs par défaut.
    """
    clean_mac = validate_mac(data.mac)
    with Session(engine) as session:
        existing = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if existing:
            return {"created": False, "mac": existing.mac, "hostname": existing.hostname,
                    "client": existing.client, "os": existing.os, "status": existing.status}
        machine = Machine(
            mac=clean_mac,
            hostname=valider_hostname(data.hostname or clean_mac, data.os),
            client=valider_texte_libre(data.client, "Client"),
            os=data.os,
            status="pending",
            organization_id=data.organization_id,
            profile_id=data.profile_id,
            ou="",
            password_hash=sha512_crypt.using(rounds=100000).hash(secrets.token_urlsafe(16)),
        )
        session.add(machine)
        _log(session, current_user, "create_machine", target_mac=clean_mac,
             details={"hostname": machine.hostname, "client": machine.client,
                      "os": machine.os, "source": "webhook"})
        session.commit()
        session.refresh(machine)
    return {"created": True, "mac": machine.mac, "hostname": machine.hostname,
            "client": machine.client, "os": machine.os, "status": machine.status}


@app.get("/machines", dependencies=[Depends(get_current_user)])
def get_all_machines(org_id: Optional[int] = None):
    with Session(engine) as session:
        query = select(Machine)
        if org_id is not None:
            query = query.where(Machine.organization_id == org_id)
        machines = session.exec(query).all()
        # Depuis quand chaque machine est dans son statut : dernier évènement de
        # déploiement, ou sa création s'il n'y en a pas. Sert à repérer, côté
        # liste, une machine BLOQUÉE — « en attente » depuis dix minutes ou depuis
        # trois semaines, rien ne les distinguait.
        derniers = dict(session.exec(
            select(DeploymentEvent.mac, func.max(DeploymentEvent.timestamp))
            .group_by(DeploymentEvent.mac)).all())
        utc = lambda d: d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)

        def statut_depuis(m: Machine) -> Optional[str]:
            dates = [d for d in (utc(derniers.get(m.mac)), utc(m.created_at)) if d]
            return max(dates).isoformat() if dates else None

        # Le compte qui porte le mot de passe conservé d'une VM Linux : root (secours
        # console), ou le compte du profil quand le site autorise le SSH par mot de
        # passe (cf. `Hypervisor.ssh_password_login`) — root n'en a alors aucun.
        hv_mdp = {h.id for h in session.exec(select(Hypervisor)).all() if h.ssh_password_login}
        profils = session.exec(select(Profile)).all()
        comptes_profil = {p.id: p.default_user for p in profils}
        # Poste physique Linux : le mot de passe conservé est celui de son
        # administrateur local (le compte du profil), root y reste verrouillé.
        profils_poste = {p.id for p in profils if p.machine_type != "server"}

        def compte_du_mdp(m: Machine) -> str:
            if m.os == "windows":
                return ""
            if m.hypervisor_id in hv_mdp and comptes_profil.get(m.profile_id):
                return comptes_profil[m.profile_id]
            if (not m.hypervisor_id and m.profile_id in profils_poste
                    and comptes_profil.get(m.profile_id)):
                return comptes_profil[m.profile_id]
            return "root"

        # « Déployée » ne veut pas dire « finie » : WinPE poste ce statut AVANT le
        # premier démarrage, et la vraie fin, ce sont les smoke tests postés en
        # dernier. Une machine déployée sans eux a vu son premier démarrage coupé
        # (PCLB070 le 04/11 : PC redémarré par un installeur, fiche restée verte).
        # Sa dernière ligne de journal dit OÙ ça s'est arrêté ; on ne la cherche
        # que pour ces machines-là, rares.
        def derniere_ligne(m: Machine) -> Optional[str]:
            # Une fiche en échec, elle, a sa cause en fin de journal : les DEUX
            # dernières lignes, car OSIRIS y écrit la cause PUIS « À faire ».
            if m.status != "failed" and (m.status != "deployed" or m.smoke_status):
                return None
            lignes = session.exec(
                select(DeployLogLine.line)
                .where(DeployLogLine.mac == m.mac, DeployLogLine.run == m.deploy_log_run)
                .order_by(DeployLogLine.id.desc())
                .limit(2 if m.status == "failed" else 1)).all()
            return "\n".join(reversed(lignes)) or None

        def tests_en_echec(m: Machine) -> list[str]:
            try:
                return [t.get("name", "") for t in json.loads(m.smoke_results or "[]") if not t.get("ok")]
            except (ValueError, AttributeError):
                return []
        return [
            {
                "id": m.id, "mac": m.mac, "deploy_mac": m.deploy_mac, "client": m.client,
                "os": m.os, "hostname": m.hostname, "ou": m.ou,
                "status": m.status, "organization_id": m.organization_id,
                "profile_id": m.profile_id, "driver_pack_id": m.driver_pack_id,
                "deployed_at": m.deployed_at.isoformat() if m.deployed_at else None,
                "hw_serial": m.hw_serial, "hw_model": m.hw_model, "hw_ram_gb": m.hw_ram_gb,
                "hw_disk_gb": m.hw_disk_gb, "hw_disk_type": m.hw_disk_type, "hw_cpu": m.hw_cpu,
                "notes": m.notes,
                "user_name": m.user_name, "user_email": m.user_email,
                "supervised": m.supervised,
                "ip_cidr": m.ip_cidr, "gateway": m.gateway, "dns_servers": m.dns_servers,
                "has_bitlocker": bool(m.bitlocker_key),
                "has_laps": bool(m.laps_password),
                "compte_mdp": compte_du_mdp(m),
                # Le compte de la personne de cette VM (nom + sudo, jamais la clé) :
                # sans lui, rien ne disait qu'un redéploiement le recréerait.
                "compte_vm": ({k: v for k, v in json.loads(m.compte).items() if k != "cle_ssh"}
                              if m.compte else None),
                "hypervisor_id": m.hypervisor_id,
                "proxmox_vm_id": m.proxmox_vm_id,
                "proxmox_node": m.proxmox_node,
                # Absent jusqu'au 18/09 : le filtre « Alertes smoke » et son compteur
                # de la liste ne trouvaient donc jamais rien.
                "smoke_status": m.smoke_status,
                "tests_en_echec": tests_en_echec(m),
                "derniere_ligne": derniere_ligne(m),
                "statut_depuis": statut_depuis(m),
                "acquittement": ({
                    "raison": m.acquitte_raison, "note": m.acquitte_note,
                    "par": m.acquitte_par,
                    "le": utc(m.acquitte_le).isoformat() if m.acquitte_le else None,
                } if m.acquitte_raison else None),
            }
            for m in machines
        ]


class AcquittementIn(SQLModel):
    # La raison TELLE QUE la liste l'affiche : c'est elle qu'on compare ensuite.
    raison: str
    note: str = ""


@app.post("/machines/{mac}/acquittement")
def acquitter_machine(mac: str, body: AcquittementIn, current_user: User = Depends(get_current_user)):
    """« J'ai vu ce souci » : retire la machine de « À traiter » tant que la
    raison reste la même et qu'elle n'est pas redéployée."""
    clean_mac = validate_mac(mac)
    raison = body.raison.strip()
    if not raison:
        raise HTTPException(status_code=422, detail="Raison à acquitter vide")
    note = body.note.strip()
    if len(raison) > 500 or len(note) > 2000:
        raise HTTPException(status_code=422, detail="Raison ou note trop longue")
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        machine.acquitte_raison = raison
        machine.acquitte_note = note
        machine.acquitte_par = current_user.email
        machine.acquitte_le = _utc_naif()
        session.add(machine)
        _log(session, current_user, "acknowledge_issue", target_mac=clean_mac,
             details={"raison": raison, "note": note} if note else {"raison": raison})
        session.commit()
    return {"ok": True}


@app.delete("/machines/{mac}/acquittement")
def annuler_acquittement(mac: str, current_user: User = Depends(get_current_user)):
    """Remet la machine dans « À traiter » (acquittement donné par erreur)."""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        if machine.acquitte_raison:
            _log(session, current_user, "unacknowledge_issue", target_mac=clean_mac,
                 details={"raison": machine.acquitte_raison})
            _effacer_acquittement(machine)
            session.add(machine)
            session.commit()
    return {"ok": True}


# Champs de la fiche machine qu'un PATCH peut remettre à null (nullable en base).
# `deploy_mac` a son propre traitement, la chaîne vide y valant aussi libération.
_MACHINE_NULLABLE_FIELDS = {"organization_id", "profile_id", "driver_pack_id", "deploy_mac"}


CHAMPS_ADRESSAGE = {"ip_cidr", "gateway", "dns_servers"}


def _ip_sans_prefixe(cidr: Optional[str]) -> str:
    return (cidr or "").split("/")[0].strip()


def _controler_adressage_fiche(session: Session, machine: Machine, changes: dict) -> None:
    """L'adressage DÉCLARÉ d'une VM, corrigé après coup (VM renumérotée à la main).

    Il ne change rien dans la VM, ni maintenant ni au redéploiement : il n'y
    entre qu'à la création (cloud-init, guestinfo). Il sert ensuite à la fiche,
    à l'hôte Zabbix et à la liste des adresses occupées du formulaire de
    création ; il doit donc être aussi juste qu'à la création. Normalise
    `changes` en place.
    """
    import types
    if machine.hypervisor_id is None:
        raise HTTPException(status_code=422, detail=(
            "L'adressage déclaré ne concerne que les VM : un PC reçoit son adresse "
            "du réseau, et sa fiche affiche celle qu'il a remontée."))
    for c in CHAMPS_ADRESSAGE & changes.keys():
        changes[c] = (changes[c] or "").strip()
    if "dns_servers" in changes:
        changes["dns_servers"] = ",".join(
            d.strip() for d in changes["dns_servers"].replace(" ", ",").split(",") if d.strip())
    final = types.SimpleNamespace(**{c: changes.get(c, getattr(machine, c) or "")
                                     for c in CHAMPS_ADRESSAGE})
    _valider_adressage(final)
    ip = _ip_sans_prefixe(final.ip_cidr)
    if ip:
        autres = session.exec(select(Machine).where(
            Machine.id != machine.id, Machine.ip_cidr != "")).all()
        prise = next((m for m in autres if _ip_sans_prefixe(m.ip_cidr) == ip), None)
        if prise:
            raise HTTPException(status_code=409, detail=(
                f"L'adresse {ip} est déjà déclarée sur la fiche {prise.hostname}. "
                f"Corriger d'abord cette fiche-là."))


def _zabbix_reporter_ip(mac: str) -> None:
    """Tâche de fond : l'adresse corrigée sur la fiche va sur l'hôte Zabbix. Le
    résultat est écrit au journal de la fiche : sans ça, un refus de Zabbix
    passerait inaperçu."""
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == mac)).first()
        if not machine:
            return
        hostname, ip = machine.hostname, _ip_sans_prefixe(machine.ip_cidr)
    resultat = zabbix.mettre_a_jour_ip(hostname, ip)
    messages = {
        "updated": f"Zabbix : adresse de l'hote mise a jour ({ip or 'aucune'})",
        "skip:hote-absent": "Zabbix : aucun hote a ce nom, adresse non reportee",
        "skip:hote-hors-osiris": "Zabbix : hote hors du groupe d'OSIRIS, adresse a corriger a la main",
        "skip:sans-interface-agent": "Zabbix : hote sans interface agent, adresse non reportee",
    }
    texte = messages.get(resultat) or (
        f"Zabbix : adresse NON mise a jour ({resultat[6:][:150]})" if resultat.startswith("error:") else "")
    if not texte:
        return
    with Session(engine) as session:
        _append_log_line(session, mac, _current_run(session, mac), _stamp(texte))
        session.commit()


@app.patch("/machines/{mac}")
def update_machine(mac: str, patch: MachinePatch, background_tasks: BackgroundTasks,
                   current_user: User = Depends(get_current_user)):
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        # exclude_unset (et non exclude_none) : seuls les champs RÉELLEMENT présents
        # dans le corps de la requête sont pris en compte. Un `null` explicite devient
        # donc une demande de vidage, là où il était auparavant ignoré — retirer le
        # pack de pilotes d'une machine n'avait aucun effet et échouait en silence.
        # L'UI n'envoie que les champs modifiés, la sémantique se rejoint.
        changes = patch.model_dump(exclude_unset=True)
        # Un `null` n'a de sens que sur les champs qui l'acceptent en base (les
        # clés étrangères) : ailleurs il ferait échouer la mise à jour. Sur les
        # champs texte, on l'ignore comme avant.
        for field in [f for f, v in changes.items() if v is None]:
            if field not in _MACHINE_NULLABLE_FIELDS:
                changes.pop(field)
        # Le couple final (nom, OS) : passer une machine en Windows peut rendre
        # trop long un nom qui était valide sous Linux.
        for champ, libelle in (("client", "Client"), ("ou", "OU")):
            if isinstance(changes.get(champ), str):
                changes[champ] = valider_texte_libre(changes[champ], libelle)
        if "hostname" in changes or "os" in changes:
            nom = valider_hostname(changes.get("hostname", machine.hostname),
                                   changes.get("os", machine.os))
            if "hostname" in changes:
                changes["hostname"] = nom
        # `deploy_mac` accepte en plus la chaîne vide comme demande de libération
        # (libérer le dongle à la main, sans attendre la fin d'un déploiement).
        audit_extra = {}
        if "deploy_mac" in changes:
            raw = (changes.pop("deploy_mac") or "").strip()
            new_deploy_mac = validate_mac(raw) if raw else None
            if new_deploy_mac:
                if new_deploy_mac == machine.mac:
                    raise HTTPException(
                        status_code=400,
                        detail="L'adaptateur ne peut pas avoir la même MAC que le PC",
                    )
                holder = session.exec(
                    select(Machine).where(
                        Machine.deploy_mac == new_deploy_mac, Machine.id != machine.id
                    )
                ).first()
                if holder:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Adaptateur déjà affecté à {holder.hostname} "
                               f"({holder.mac}) — le libérer d'abord",
                    )
            machine.deploy_mac = new_deploy_mac
            audit_extra["deploy_mac"] = new_deploy_mac
        ip_changee = False
        if CHAMPS_ADRESSAGE & changes.keys():
            ancienne_ip = _ip_sans_prefixe(machine.ip_cidr)
            _controler_adressage_fiche(session, machine, changes)
            audit_extra["adressage_avant"] = {c: getattr(machine, c) or "" for c in CHAMPS_ADRESSAGE}
            ip_changee = _ip_sans_prefixe(changes.get("ip_cidr", machine.ip_cidr)) != ancienne_ip
        for field, value in changes.items():
            setattr(machine, field, value)
        # Seuls ces champs changent la licence à poser : modifier le nom ou l'OU
        # d'une machine déjà en place ne doit pas être bloqué.
        if {"organization_id", "profile_id", "os"} & changes.keys():
            _exiger_licences(session, machine.os, _resolve_profile(session, machine),
                             machine.organization_id)
        session.add(machine)
        _log(session, current_user, "update_machine", target_mac=clean_mac,
             details={**changes, **audit_extra})
        session.commit()
        session.refresh(machine)
        if ip_changee and machine.status == "deployed" and machine.supervised:
            background_tasks.add_task(_zabbix_reporter_ip, clean_mac)
        return {
            "id": machine.id, "mac": machine.mac, "client": machine.client,
            "os": machine.os, "hostname": machine.hostname, "ou": machine.ou,
            "status": machine.status, "organization_id": machine.organization_id,
            "deploy_mac": machine.deploy_mac, "supervised": machine.supervised,
        }


@app.get("/machines/{mac}/zabbix")
def etat_zabbix_machine(mac: str, _: User = Depends(require_admin)):
    """L'hôte Zabbix de la machine, pour la fenêtre de suppression : existe-t-il,
    est-il dans le groupe d'OSIRIS (seul cas où OSIRIS y touchera) ?"""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        hostname = machine.hostname
    return zabbix.etat_hote(hostname)


@app.delete("/machines/{mac}")
async def delete_machine(mac: str, destroy_proxmox: bool = False, zabbix_action: str = Query("rien", alias="zabbix"),
                         current_user: User = Depends(require_admin)):
    """Supprime la fiche, et sur demande la VM et/ou son hôte Zabbix.

    `zabbix` : rien | desactiver | supprimer. Traité APRÈS la destruction de la VM
    (une VM qui refuse de mourir garde ainsi sa supervision) et AVANT la fiche. Un
    échec Zabbix n'arrête pas la suppression — la VM est peut-être déjà détruite,
    et une fiche sans VM serait pire — mais il est rendu à l'opérateur."""
    if zabbix_action not in zabbix.ACTIONS_RETRAIT:
        raise HTTPException(status_code=422, detail=(
            f"Choix Zabbix inconnu : {zabbix_action} (attendu : {', '.join(zabbix.ACTIONS_RETRAIT)})."))
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        vm_id = machine.proxmox_vm_id
        hv_id = machine.hypervisor_id
        node = machine.proxmox_node
        hostname = machine.hostname
        client = machine.client
        h = session.get(Hypervisor, hv_id) if (destroy_proxmox and vm_id and hv_id) else None

    if destroy_proxmox and vm_id and hv_id and h:
        # Identité vérifiée AVANT la purge. Un numéro de VM est recyclé par Proxmox :
        # sans ce contrôle, une fiche périmée fait détruire la VM qui a hérité du
        # numéro. `tolerer_absente` parce qu'une VM déjà disparue de l'hyperviseur
        # n'est pas une erreur — il reste justement à retirer sa fiche. En revanche
        # un numéro ÉTRANGER lève 409 et interrompt tout : on ne supprime alors même
        # pas la fiche, seul l'opérateur peut trancher ce qu'est devenue la VM.
        h, vm_id, node = await _vm_verifiee(clean_mac, "destruction de la VM",
                                            tolerer_absente=True)
        # Sur vSphere, `_vm_verifiee` ne vérifie rien : l'UUID s'y lit par pyvmomi,
        # pas par l'API Proxmox. Le nom prend donc le relais — c'est le seul chemin
        # destructeur de ce provider, et un `Destroy_Task` ne se rattrape pas.
        # Côté Proxmox on ne le passe PAS : l'identité y est déjà prouvée par l'UUID,
        # et un second contrôle par le nom refuserait une VM légitimement renommée.
        nom_attendu = hostname if (h.type or "").lower() == "vsphere" else ""
        # Par le provider : la destruction n'a rien de commun entre un appel
        # Proxmox et un Destroy_Task vSphere. Une VM déjà absente n'est pas une
        # erreur (le provider ne fait alors rien) ; en revanche un échec de
        # destruction REMONTE et la fiche reste. L'avaler retirait la fiche d'une
        # VM toujours allumée et affichait « supprimée » : vu le 25/09.
        await _provider(h).destroy_vm(h, node, vm_id, nom_attendu=nom_attendu, strict=True)

    # Appel synchrone (urllib) : hors de la boucle, comme tout appel bloquant.
    try:
        resultat_zabbix = await run_in_threadpool(zabbix.retirer_hote, hostname, zabbix_action)
    except Exception as e:      # noqa: BLE001 — rendu à l'opérateur, pas avalé
        _hv_log.warning("Zabbix : hôte %s non traité (%s) : %s", hostname, zabbix_action, e)
        resultat_zabbix = f"echec: {e}"

    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if machine:
            _log(session, current_user, "delete_machine", target_mac=clean_mac,
                 details={"hostname": hostname, "client": client, "destroy_proxmox": destroy_proxmox,
                          "zabbix": resultat_zabbix})
            session.delete(machine)
            session.commit()
    return {"zabbix": resultat_zabbix}


class VmPowerBody(SQLModel):
    action: str  # "start" | "shutdown" | "stop" | "reboot"


@app.post("/machines/{mac}/vm-power")
async def vm_power(mac: str, body: VmPowerBody, current_user: User = Depends(require_admin)):
    """Contrôle l'état d'alimentation d'une VM Proxmox (start/shutdown/stop/reboot)."""
    if body.action not in ("start", "shutdown", "stop", "reboot"):
        raise HTTPException(status_code=400, detail="Action invalide")
    clean_mac = validate_mac(mac)
    # `stop` est un arrêt franc : sur la mauvaise VM, c'est une coupure de service.
    h, vm_id, node = await _vm_verifiee(clean_mac, f"alimentation {body.action}")
    await _proxmox_post(h,
        f"/api2/json/nodes/{node}/qemu/{vm_id}/status/{body.action}")
    return {"ok": True, "action": body.action}


@app.get("/machines/{mac}/vm-status")
async def vm_status(mac: str, _: User = Depends(get_current_user)):
    """Retourne le statut d'alimentation live d'une VM Proxmox."""
    clean_mac = validate_mac(mac)
    # Vérifié même en lecture : c'est l'appel le plus fréquent de l'interface, donc
    # celui qui fera remonter une divergence fiche/hyperviseur le plus tôt. Afficher
    # la charge d'une VM étrangère sous le nom d'une des nôtres serait pire que
    # l'erreur 409 qui l'annonce.
    h, vm_id, node = await _vm_verifiee(clean_mac, "lecture du statut")
    data = await _proxmox_get(h,
        f"/api2/json/nodes/{node}/qemu/{vm_id}/status/current")
    return {
        "vm_id":  vm_id,
        "node":   node,
        "status": data.get("status", "unknown"),  # "running" | "stopped" | "paused"
        "cpu":    round(data.get("cpu", 0) * 100, 1),
        "mem_mb": round(data.get("mem", 0) / 1048576),
        "uptime": data.get("uptime", 0),
    }


@app.get("/machines/{mac}/adresse")
async def adresse_machine(mac: str, _: User = Depends(get_current_user)):
    """L'adresse où joindre la machine, et d'où on la tient — de la plus sûre à
    la moins sûre :

    - « constatee » : lue EN DIRECT par l'hyperviseur (agent invité, VMware Tools)
      sur la carte de la fiche. Vraie maintenant.
    - « remontee »  : celle que la machine a vue sur elle-même au premier démarrage.
      Seule source sans agent invité ; un bail DHCP a pu changer depuis.
    - « declaree »  : celle saisie à la création. Rien ne prouve qu'elle est portée.
    """
    import asyncio
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        h = session.get(Hypervisor, machine.hypervisor_id) if machine.hypervisor_id else None
        profil = session.get(Profile, machine.profile_id) if machine.profile_id else None
    # Le compte à proposer dans « ssh compte@ip » : celui du profil, sous Linux
    compte = (profil.default_user or "") if profil and machine.os != "windows" else ""
    declaree = (machine.ip_cidr or "").split("/")[0].strip()
    if h and machine.proxmox_vm_id:
        try:
            live = await asyncio.wait_for(_provider(h).adresses_de_la_carte(
                h, machine.proxmox_node, machine.proxmox_vm_id, clean_mac), timeout=15)
        except Exception:      # noqa: BLE001 — pas d'agent, VM éteinte, hyperviseur muet
            live = []
        if live:
            return {"ip": declaree if declaree in live else live[0], "ips": live,
                    "source": "constatee", "le": None, "compte": compte, "declaree": declaree}
    if machine.ip_constatee:
        at = machine.ip_constatee_at
        return {"ip": machine.ip_constatee, "ips": [machine.ip_constatee], "source": "remontee",
                "le": (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).isoformat() if at else None,
                "compte": compte, "declaree": declaree}
    if declaree:
        return {"ip": declaree, "ips": [declaree], "source": "declaree", "le": None, "compte": compte,
                "declaree": declaree}
    return {"ip": "", "ips": [], "source": "", "le": None, "compte": compte, "declaree": ""}


class SnapshotCreateBody(SQLModel):
    name: str
    description: str = ""


def _get_vm_and_hypervisor(mac: str) -> tuple:
    """Retourne (h, vm_id, node) pour une machine VM, ou lève 404."""
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == mac)).first()
        if not machine or not machine.proxmox_vm_id or not machine.hypervisor_id:
            raise HTTPException(status_code=404, detail="Machine introuvable ou non liée à Proxmox")
        h = session.get(Hypervisor, machine.hypervisor_id)
        if not h:
            raise HTTPException(status_code=404, detail="Hyperviseur introuvable")
        return h, machine.proxmox_vm_id, machine.proxmox_node


@app.get("/machines/{mac}/snapshots")
async def list_snapshots(mac: str, _: User = Depends(require_admin)):
    clean_mac = validate_mac(mac)
    h, vm_id, node = await _vm_verifiee(clean_mac, "liste des snapshots")
    data = await _proxmox_get(h, f"/api2/json/nodes/{node}/qemu/{vm_id}/snapshot")
    return data if isinstance(data, list) else []


@app.post("/machines/{mac}/snapshots", status_code=201)
async def create_snapshot(mac: str, body: SnapshotCreateBody, current_user: User = Depends(require_admin)):
    import re as _re
    if not body.name or not _re.match(r'^[a-zA-Z0-9_\-]{1,40}$', body.name):
        raise HTTPException(status_code=400, detail="Nom de snapshot invalide (alphanumérique, tirets, underscores, max 40 chars)")
    clean_mac = validate_mac(mac)
    h, vm_id, node = await _vm_verifiee(clean_mac, f"création du snapshot « {body.name} »")
    upid = await _proxmox_post(h, f"/api2/json/nodes/{node}/qemu/{vm_id}/snapshot", {
        "snapname": body.name,
        "description": body.description,
    })
    if isinstance(upid, str):
        await _proxmox_wait_task(h, node, upid)
    return {"ok": True, "name": body.name}


@app.post("/machines/{mac}/snapshots/{name}/rollback")
async def rollback_snapshot(mac: str, name: str, _: User = Depends(require_admin)):
    clean_mac = validate_mac(mac)
    # Perte de données garantie sur la mauvaise VM : tout ce qui a été écrit depuis
    # le snapshot disparaît, et rien ne le rattrape.
    h, vm_id, node = await _vm_verifiee(clean_mac, f"retour arrière sur le snapshot « {name} »")
    upid = await _proxmox_post(h, f"/api2/json/nodes/{node}/qemu/{vm_id}/snapshot/{name}/rollback", {"start": 0})
    if isinstance(upid, str):
        await _proxmox_wait_task(h, node, upid)
    return {"ok": True}


@app.delete("/machines/{mac}/snapshots/{name}", status_code=204)
async def delete_snapshot(mac: str, name: str, _: User = Depends(require_admin)):
    clean_mac = validate_mac(mac)
    h, vm_id, node = await _vm_verifiee(clean_mac, f"suppression du snapshot « {name} »")
    upid = await _proxmox_delete(h, f"/api2/json/nodes/{node}/qemu/{vm_id}/snapshot/{name}")
    if isinstance(upid, str):
        await _proxmox_wait_task(h, node, upid)


def _signaler_fiche(background_tasks: BackgroundTasks, mac: str) -> None:
    """Prévient les écrans ouverts que la fiche a changé (clés, inventaire…).

    Seuls le statut, l'avancement et les tests étaient diffusés : une clé
    BitLocker ou un mot de passe LAPS remonté n'apparaissait qu'après avoir
    rafraîchi la page. On n'envoie PAS la valeur — l'écran relit la fiche, et
    les secrets restent derrière leur bouton (et leur trace d'audit).
    Tâche de fond : diffusée dans la boucle de l'API, après la réponse.
    """
    background_tasks.add_task(manager.broadcast, {"type": "fiche", "mac": mac})


@app.post("/machines/{mac}/hardware")
def post_hardware(mac: str, data: dict, background_tasks: BackgroundTasks,
                  jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """Remonte les infos materiel collectees au premier demarrage (sans auth - appele par la machine)."""
    clean_mac = validate_mac(mac)
    _controler_jeton_mac(clean_mac, jeton, "hardware")
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        machine.hw_serial = (data.get("serial") or "")[:128]
        machine.hw_model  = (data.get("model") or "")[:128]
        machine.hw_ram_gb = int(data.get("ram_gb") or 0)
        machine.hw_disk_gb = int(data.get("disk_gb") or 0)
        machine.hw_disk_type = (data.get("disk_type") or "")[:64]
        machine.hw_cpu    = (data.get("cpu") or "")[:128]
        session.add(machine)
        session.commit()
    _signaler_fiche(background_tasks, clean_mac)
    return {"detail": "ok"}


@app.post("/machines/{mac}/bitlocker-key")
def post_bitlocker_key(mac: str, data: dict, background_tasks: BackgroundTasks,
                       jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """Stocke la cle de recuperation et/ou le PIN BitLocker chiffres (sans auth - appele par la machine en firstboot)."""
    clean_mac = validate_mac(mac)
    _controler_jeton_mac(clean_mac, jeton, "bitlocker-key")
    key = (data.get("key") or "").strip()
    pin = (data.get("pin") or "").strip()
    if not key and not pin:
        raise HTTPException(status_code=400, detail="Cle ou PIN manquant")
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        # Cette route est anonyme : hors déploiement, écraser la clé conservée
        # suffirait à rendre un disque irrécupérable le jour où on en aurait besoin.
        # Une PREMIÈRE clé reste acceptée à tout moment (chiffrement activé plus tard).
        if (machine.bitlocker_key or machine.bitlocker_pin) and not _fenetre_ouverte(session, machine):
            raise HTTPException(status_code=409, detail=(
                "Une clé BitLocker est déjà conservée pour cette machine : elle ne "
                "se remplace que pendant un déploiement."))
        if key:
            machine.bitlocker_key = encrypt(key)
        if pin:
            machine.bitlocker_pin = encrypt(pin)
        session.add(machine)
        session.commit()
    _signaler_fiche(background_tasks, clean_mac)
    return {"detail": "ok"}


@app.get("/machines/{mac}/bitlocker-key")
def get_bitlocker_key(mac: str, current_user: User = Depends(require_admin)):
    """Retourne la cle de recuperation et le PIN BitLocker en clair (admins uniquement)."""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        if not machine.bitlocker_key and not machine.bitlocker_pin:
            raise HTTPException(status_code=404, detail="Aucune donnee BitLocker enregistree")
        return {
            "key": decrypt(machine.bitlocker_key) if machine.bitlocker_key else None,
            "pin": decrypt(machine.bitlocker_pin) if machine.bitlocker_pin else None,
            "hostname": machine.hostname,
        }


@app.post("/machines/{mac}/laps-password")
def post_laps_password(mac: str, data: dict, background_tasks: BackgroundTasks,
                       jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """Stocke le mot de passe admin local (LAPS) chiffre (sans auth - appele par la machine en firstboot ou rotation)."""
    clean_mac = validate_mac(mac)
    _controler_jeton_mac(clean_mac, jeton, "laps-password")
    password = (data.get("password") or "").strip()
    if not password:
        raise HTTPException(status_code=400, detail="Mot de passe manquant")
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        # Anonyme lui aussi : hors déploiement et hors échéance de rotation,
        # écraser le mot de passe conservé priverait les admins du seul accès
        # administrateur local connu.
        if machine.laps_password and not _fenetre_ouverte(session, machine) \
                and not _rotation_laps_due(session, machine)[0]:
            raise HTTPException(status_code=409, detail=(
                "Rotation non due : le mot de passe conservé ne se remplace que "
                "pendant un déploiement ou à l'échéance de rotation."))
        machine.laps_password = encrypt(password)
        machine.laps_rotated_at = datetime.now(timezone.utc)
        session.add(machine)
        session.commit()
    _signaler_fiche(background_tasks, clean_mac)
    return {"detail": "ok"}


def _rotation_laps_due(session: Session, machine: Machine) -> tuple[bool, Optional[datetime]]:
    """La rotation LAPS est-elle due ? (due, échéance). Partagé par la route qui le
    dit au script de rotation et par celle qui accepte le nouveau mot de passe."""
    if not machine.profile_id:
        return False, None
    profile = session.get(Profile, machine.profile_id)
    if not profile or profile.laps_rotation_days == 0:
        return False, None
    # Partir de la date de derniere rotation, ou du deploiement, ou de l'epoque
    last = machine.laps_rotated_at or machine.deployed_at
    if not last:
        return True, None
    last_utc = last.replace(tzinfo=timezone.utc) if last.tzinfo is None else last
    due_at = last_utc + timedelta(days=profile.laps_rotation_days)
    return datetime.now(timezone.utc) >= due_at, due_at


@app.get("/machines/{mac}/laps-due")
def laps_due(mac: str, jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """
    Verifie si la rotation LAPS est due pour cette machine.
    Sans auth : appele par le script de renouvellement au demarrage Windows.
    Retourne {due: true} si la rotation est activee sur le profil et que la
    periode est ecoulee depuis la derniere rotation (ou depuis le deploiement).
    """
    clean_mac = validate_mac(mac)
    _controler_jeton_mac(clean_mac, jeton, "laps-due")
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            return {"due": False}
        due, due_at = _rotation_laps_due(session, machine)
        return {"due": due, **({"due_at": due_at.isoformat()} if due_at else {})}


@app.delete("/machines/{mac}/compte", status_code=204)
def retirer_compte_vm(mac: str, current_user: User = Depends(require_admin)):
    """Retire de la fiche le compte de la personne de cette VM.

    N'agit PAS sur la machine : le compte qui y existe reste en place. Sert quand
    il a été supprimé ou remplacé à la main — sans quoi un redéploiement le
    recréerait, avec sa clé et son éventuel sudo."""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        ancien = json.loads(machine.compte).get("nom", "") if machine.compte else ""
        machine.compte = ""
        session.add(machine)
        _log(session, current_user, "retirer_compte_vm", target_mac=clean_mac,
             details={"hostname": machine.hostname, "compte": ancien})
        session.commit()


@app.get("/machines/{mac}/laps-password")
def get_laps_password(mac: str, current_user: User = Depends(require_admin)):
    """Retourne le mot de passe admin local en clair (admins uniquement)."""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        if not machine.laps_password:
            raise HTTPException(status_code=404, detail="Aucun mot de passe LAPS enregistre")
        # Posé AVANT le dernier lancement de déploiement : c'est celui de
        # l'installation précédente. Le 30/11, la fiche l'affichait sans réserve
        # pendant un redéploiement, et il était refusé six fois en console.
        lance = session.exec(select(func.max(DeploymentEvent.timestamp)).where(
            DeploymentEvent.mac == clean_mac, DeploymentEvent.status == "pending")).one()
        utc = lambda d: d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)
        perime = bool(lance and machine.laps_rotated_at
                      and utc(machine.laps_rotated_at) < utc(lance))
        return {
            "password": decrypt(machine.laps_password),
            "hostname": machine.hostname,
            "perime": perime,
        }


@app.post("/machines/{mac}/smoke-tests")
def post_smoke_tests(mac: str, data: dict, jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """
    Recoit le rapport de smoke tests envoye par le script firstboot en fin de deploiement.
    Pas d'auth : appele par la machine elle-meme comme les autres callbacks firstboot.
    Payload : {"tests": [{"name": "...", "ok": true/false, "detail": "..."}]}
    """
    clean_mac = validate_mac(mac)
    _controler_jeton_mac(clean_mac, jeton, "smoke-tests")
    tests = data.get("tests", [])
    if not isinstance(tests, list):
        raise HTTPException(status_code=400, detail="Format invalide : 'tests' doit etre une liste")
    overall = "ok" if all(t.get("ok", False) for t in tests) else "warnings"
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        machine.smoke_status = overall
        machine.smoke_results = json.dumps(tests, ensure_ascii=False)
        # L'IP vue par la machine elle-même : seule source en DHCP sans agent invité
        ip = str(data.get("ip") or "").strip()
        try:
            adr = ipaddress.IPv4Address(ip)
            if not (adr.is_loopback or adr.is_link_local or adr.is_unspecified or adr.is_multicast):
                machine.ip_constatee = ip
                machine.ip_constatee_at = datetime.now(timezone.utc)
        except ValueError:
            pass
        session.add(machine)
        session.commit()
    import threading
    def _ws_notify():
        try:
            loop = asyncio.new_event_loop()
            loop.run_until_complete(
                # Appel à deux arguments jusqu'au 18/09 : TypeError avalé par le
                # `except` ci-dessous, les résultats n'arrivaient jamais en direct.
                manager.broadcast({"mac": clean_mac, "type": "smoke", "smoke_status": overall, "tests": tests})
            )
            loop.close()
        except Exception:
            pass
    threading.Thread(target=_ws_notify, daemon=True).start()
    return {"detail": "ok", "status": overall, "tests_count": len(tests),
            "failed": sum(1 for t in tests if not t.get("ok", False))}


@app.post("/machines/{mac}/redeploy-now", dependencies=[Depends(get_current_user)])
def redeploy_now(mac: str, background_tasks: BackgroundTasks):
    """Relance le déploiement d'une machine : nouvelle tentative en attente, et une
    VM Windows renvoyée sur son CD WinPE.

    Envoyait aussi un paquet Wake-on-LAN — vers une adresse de diffusion écrite en
    dur qui ne correspondait à aucun réseau d'OSIRIS : il ne réveillait rien, et
    l'écran annonçait « WoL envoyé ». Retiré le 18/09 avec le reste du WoL, que
    personne n'utilisait."""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        _exiger_licences(session, machine.os, _resolve_profile(session, machine),
                         machine.organization_id)
        _open_new_deploy_run(machine)
        _record_deploy_event(session, machine, "pending")
        session.add(machine)
        session.commit()
    # Une VM n'a pas de WoL : ce qui la fait redeployer, c'est de la renvoyer sur son
    # CD WinPE. Sans ca, elle rebooterait sur le Windows deja installe.
    background_tasks.add_task(_orienter_boot_vm_windows, clean_mac, True)
    return {"detail": f"Machine {clean_mac} repassée en attente de déploiement"}


@app.get("/dashboard", dependencies=[Depends(get_current_user)])
def get_dashboard():
    """Statistiques globales pour le tableau de bord."""
    now = datetime.now(timezone.utc)
    stuck_deploying_threshold = now - timedelta(minutes=30)
    failed_threshold = now - timedelta(hours=24)

    with Session(engine) as session:
        machines = session.exec(select(Machine)).all()
        orgs = {o.id: o.name for o in session.exec(select(Organization)).all()}

        # Stats globales par statut
        status_counts = {"pending": 0, "deploying": 0, "deployed": 0, "failed": 0}
        for m in machines:
            status_counts[m.status] = status_counts.get(m.status, 0) + 1

        # Stats par organisation
        org_stats: dict = {}
        for m in machines:
            oid = m.organization_id or 0
            if oid not in org_stats:
                org_stats[oid] = {
                    "org_id": oid,
                    "org_name": orgs.get(oid, "Sans organisation"),
                    "pending": 0, "deploying": 0, "deployed": 0, "failed": 0, "total": 0,
                }
            org_stats[oid][m.status] = org_stats[oid].get(m.status, 0) + 1
            org_stats[oid]["total"] += 1

        # Alertes : machines bloquees
        alerts = []
        for m in machines:
            if m.status == "deploying":
                # On cherche le dernier evenement deploying
                last_ev = session.exec(
                    select(DeploymentEvent)
                    .where(DeploymentEvent.mac == m.mac, DeploymentEvent.status == "deploying")
                    .order_by(DeploymentEvent.timestamp.desc())
                ).first()
                if last_ev and last_ev.timestamp.replace(tzinfo=timezone.utc) < stuck_deploying_threshold:
                    alerts.append({"type": "stuck_deploying", "hostname": m.hostname, "mac": m.mac,
                                   "since": last_ev.timestamp.isoformat()})
            elif m.status == "failed":
                last_ev = session.exec(
                    select(DeploymentEvent)
                    .where(DeploymentEvent.mac == m.mac, DeploymentEvent.status == "failed")
                    .order_by(DeploymentEvent.timestamp.desc())
                ).first()
                if last_ev and last_ev.timestamp.replace(tzinfo=timezone.utc) > failed_threshold:
                    alerts.append({"type": "failed_recent", "hostname": m.hostname, "mac": m.mac,
                                   "since": last_ev.timestamp.isoformat()})

        # Derniers deploiements termines
        recent_events = session.exec(
            select(DeploymentEvent)
            .where(DeploymentEvent.status.in_(["deployed", "failed"]))
            .order_by(DeploymentEvent.timestamp.desc())
            .limit(15)
        ).all()

        return {
            "status_counts": status_counts,
            "total_machines": len(machines),
            "org_stats": list(org_stats.values()),
            "alerts": alerts,
            "recent_deployments": [
                {
                    "hostname": e.hostname, "mac": e.mac, "status": e.status,
                    "os": e.os, "profile_name": e.profile_name,
                    "timestamp": e.timestamp.isoformat(),
                }
                for e in recent_events
            ],
        }


@app.get("/audit-logs", dependencies=[Depends(require_admin)])
def get_audit_logs(
    limit: int = 100,
    skip: int = 0,
    action: str = "",
    user_email: str = "",
    mac: str = "",
):
    with Session(engine) as session:
        q = select(AuditLog).order_by(AuditLog.timestamp.desc())
        if action:
            q = q.where(AuditLog.action == action)
        if user_email:
            q = q.where(AuditLog.user_email.contains(user_email))
        if mac:
            clean = mac.replace(":", "").replace("-", "").lower()
            q = q.where(AuditLog.target_mac == clean)
        q = q.offset(skip).limit(limit)
        logs = session.exec(q).all()
        return [
            {
                "id": l.id,
                "timestamp": l.timestamp.isoformat(),
                "user_email": l.user_email,
                "action": l.action,
                "target_mac": l.target_mac,
                "details": json.loads(l.details) if l.details else None,
            }
            for l in logs
        ]


# WinPE attend 11 s après son statut final puis redémarre ; large marge pour ce
# redémarrage, qui est ce qui écrit réellement ses fichiers sur le disque.
DELAI_FIN_WINPE_S = 30


async def _orienter_boot_vm_windows(mac: str, vers_winpe: bool) -> None:
    """
    Fait pointer le démarrage d'une VM Windows vers le CD WinPE ou vers son disque.

    Une VM ne sait pas amorcer par le réseau (l'OVMF de Proxmox n'expose aucune
    entrée PXE) : WinPE lui arrive par CD-ROM. Il faut donc dire à la VM quand
    regarder ce CD, et c'est OSIRIS qui le sait.

    - `vers_winpe=True`  (création, redéploiement) : CD d'abord.
    - `vers_winpe=False` (déploiement terminé)     : disque seul.

    Sans la seconde bascule, la VM rebooterait sur WinPE à chaque démarrage et ne
    lancerait jamais son Windows. Sans la première, un redéploiement resterait sans
    effet : le disque, désormais amorçable, garderait la main.

    ⚠️ Écrire l'ordre ne suffit PAS. Proxmox met de côté toute modification faite sur
    une VM allumée, et ne la relit qu'au prochain démarrage **du processus QEMU** :
    le redémarrage que WinPE déclenche lui-même (`wpeutil reboot`) n'en est pas un.
    Sans le cycle d'alimentation ci-dessous, la VM repart donc sur le CD, WinPE
    rappelle OSIRIS, et seul le garde-fou anti-redéploiement empêche l'effacement du
    Windows fraîchement posé — la machine reste alors figée sur son `pause`.
    Constaté sur SRV-WIN-TPL le 2026-08-06.

    Le cycle n'a lieu que s'il y a vraiment quelque chose en attente. C'est ce qui
    rend l'appel idempotent, et surtout inoffensif au second `deployed` — celui que
    le firstboot poste après l'OOBE, où redémarrer de force couperait un Windows en
    pleine configuration.

    Best-effort : ce réglage ne doit jamais faire échouer le rapport de statut d'une
    machine, qui est la seule voix qu'elle ait.
    """
    try:
        with Session(engine) as session:
            machine = session.exec(select(Machine).where(Machine.mac == mac)).first()
            if not machine or not machine.proxmox_vm_id or not machine.hypervisor_id:
                return
            if (machine.os or "").lower() != "windows":
                return
            h = session.get(Hypervisor, machine.hypervisor_id)
            node, vm_id = machine.proxmox_node, machine.proxmox_vm_id
        # vSphere gère ses lecteurs autrement : rien à faire ici pour l'instant.
        if not h or h.type != "proxmox":
            return

        # C'est LE chemin le plus destructeur d'OSIRIS : renvoyer une VM sur le CD
        # WinPE, c'est réinstaller son disque. Il ne s'exécute donc que sur une VM
        # dont l'identité est prouvée. `_vm_verifiee` lève 409 sur un numéro
        # étranger — l'exception est rattrapée plus bas (best-effort), mais le refus
        # est déjà inscrit à l'audit, et surtout : rien n'a été touché.
        h, vm_id, node = await _vm_verifiee(
            mac, "retour sur le CD WinPE" if vers_winpe else "démarrage sur le disque")

        base = f"/api2/json/nodes/{node}/qemu/{vm_id}"
        ordre = "order=ide2;sata0" if vers_winpe else "order=sata0"
        await _proxmox_put(h, f"{base}/config", {"boot": ordre})
        _hv_log.info("VM %s (%s) : ordre de démarrage → %s", vm_id, mac, ordre)

        en_attente = any(
            e.get("key") == "boot" and e.get("pending") is not None
            for e in await _proxmox_get(h, f"{base}/pending")
        )
        if not en_attente:
            return

        # Arrêt franc et non `reboot` : seul un nouveau processus QEMU relit la
        # configuration. Mais pas tout de suite : à l'annonce de « deployed », les
        # derniers fichiers de WinPE (unattend.xml, firstboot, osiris.cfg) sont encore
        # dans le cache d'écriture, et couper là les fait disparaître du disque. La
        # VM finissait alors en OOBE manuel, sans firstboot : ni jonction, ni IPv6
        # coupé, ni jeton. Constaté le 2026-10-30 sur le disque d'une VM capturée.
        # On laisse passer le `wpeutil reboot` de WinPE, qui vide ce cache. La VM
        # repart sur le CD, sans risque : la fiche est `deployed`, déploiement refusé.
        if not vers_winpe:
            await asyncio.sleep(DELAI_FIN_WINPE_S)
        _hv_log.info("VM %s : ordre en attente, cycle d'alimentation pour l'appliquer", vm_id)
        # L'arrêt et le démarrage sont des tâches : le POST rend la main tout de suite,
        # et un démarrage lancé pendant l'arrêt est refusé (« can't lock file »), VM
        # laissée éteinte. Un arrêt a pris 71 s le 2026-10-30 : aucun délai fixe ne va.
        try:
            tache = await _proxmox_post(h, f"{base}/status/stop")
            if isinstance(tache, str) and tache.startswith("UPID:"):
                await _proxmox_wait_task(h, node, tache, max_wait=180)
        except HTTPException:
            pass          # déjà éteinte : il reste à l'allumer
        tache = await _proxmox_post(h, f"{base}/status/start")
        if isinstance(tache, str) and tache.startswith("UPID:"):
            await _proxmox_wait_task(h, node, tache)
        _hv_log.info("VM %s : redémarrée à froid, ordre de démarrage appliqué", vm_id)
    except Exception as e:
        _hv_log.warning("Ordre de démarrage non appliqué sur la VM de %s : %s", mac, e)
        # Une VM restée éteinte ne se plaindra jamais : c'est à OSIRIS de le dire.
        try:
            with Session(engine) as session:
                _append_log_line(session, mac, _current_run(session, mac), _stamp(
                    "VM non redemarree par OSIRIS : verifier son etat et son ordre de "
                    f"demarrage dans l'hyperviseur ({str(getattr(e, 'detail', e))[:150]})"))
                session.commit()
        except Exception:
            _hv_log.exception("Panne de redémarrage non journalisée (%s)", mac)


@app.post("/machines/{mac}/status")
@limiter.limit("10/minute")
def report_machine_status(request: Request, mac: str, status: str, background_tasks: BackgroundTasks,
                          operateur: Optional[User] = Depends(get_current_user_optional),
                          jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """Appelé par la machine elle-même via curl pendant l'installation."""
    clean_mac = validate_mac(mac)
    # Un opérateur connecté n'a pas de jeton de machine : c'est la machine qui en a un
    if operateur is None:
        _controler_jeton_mac(clean_mac, jeton, "status")
    valid = {"pending", "deploying", "deployed", "failed"}
    if status not in valid:
        raise HTTPException(status_code=400, detail=f"Statut invalide. Valeurs : {valid}")

    # ── `pending` veut dire « réinstalle-toi » : réservé aux opérateurs ────────
    # Cette route est SANS authentification, et elle doit le rester : c'est la
    # seule voix des machines en cours de déploiement, qui n'ont aucun identifiant
    # à présenter. Mais poster `pending` ne rapporte rien — ça DÉCLENCHE : nouveau
    # journal de déploiement, et surtout retour de la VM sur son CD WinPE, qui
    # réinstalle le disque. Il suffisait donc d'atteindre OSIRIS et de connaître
    # une MAC enregistrée pour faire effacer une machine.
    # Aucune machine ne poste jamais ce statut — les scripts générés ne rapportent
    # que deploying / deployed / failed — et l'interface, elle, envoie son jeton
    # (bouton « Redéployer »). Le fermer ne casse donc aucun appel légitime.
    if status == "pending" and operateur is None:
        _hv_log.warning(
            "Remise en attente REFUSÉE sur %s : appel non authentifié depuis %s",
            clean_mac, request.client.host if request.client else "?")
        with Session(engine) as session:
            _log_systeme(session, "redeploiement_refuse", target_mac=clean_mac, details={
                "motif": "appel non authentifié",
                "ip": request.client.host if request.client else "",
            })
            session.commit()
        raise HTTPException(status_code=401, detail=(
            "Repasser une machine « en attente » relance son déploiement et efface "
            "son disque : l'action est réservée aux opérateurs authentifiés. Une "
            "machine ne rapporte que « deploying », « deployed » ou « failed »."))

    deployed_at = None
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        # Le meme statut peut etre poste plusieurs fois (ex: "deployed" par WinPE
        # juste avant le reboot PUIS par le firstboot apres l'OOBE). On ne journalise
        # l'evenement et n'envoie le webhook que sur un VRAI changement de statut,
        # pour eviter les doublons dans "Deploiements recents" / les notifications.
        # Anonyme = la machine elle-même : elle ne parle que PENDANT son
        # déploiement. Sans ce verrou, poster « deploying » ou « failed » sur une
        # machine déployée rouvrait la fenêtre où ses scripts — et leurs
        # identifiants — redeviennent servis.
        if operateur is None and not _fenetre_ouverte(session, machine):
            raise HTTPException(status_code=409, detail=(
                "Cette machine n'est pas en cours de déploiement : son statut ne se "
                "change plus que depuis OSIRIS."))
        status_changed = (machine.status != status)
        if operateur is not None and status_changed:
            # Jusqu'au 03/12, un statut changé par un opérateur ne laissait aucune trace.
            _log(session, operateur, "set_status", target_mac=clean_mac,
                 details={"ancien": machine.status, "nouveau": status})
        machine.status = status
        if status == "deployed":
            deployed_at = _marquer_deploye(session, machine)
        if status == "pending":
            # Un redeploiement ouvre un NOUVEAU journal au lieu d'effacer le precedent :
            # c'est justement apres une tentative ratee qu'on relance, et c'est cette
            # trace-la qu'on veut encore pouvoir lire.
            _open_new_deploy_run(machine)
        # WinPE poste "deployed" JUSTE AVANT de rebooter : c'est le seul instant ou
        # l'on sait que le disque est amorcable et que le CD ne doit plus servir.
        # Attendre le "deployed" du firstboot serait trop tard — la VM aurait deja
        # redemarre sur WinPE entre-temps.
        if status in ("deployed", "pending"):
            background_tasks.add_task(_orienter_boot_vm_windows, clean_mac,
                                      status == "pending")
        if status_changed:
            _record_deploy_event(session, machine, status)
        elif status == "deployed":
            # "deployed" est poste 2x : par WinPE juste avant le reboot (pour eviter
            # une boucle de redeploiement au reboot) PUIS par le firstboot a la vraie
            # fin. On garde UN seul evenement, mais on avance son horodatage au dernier
            # post (firstboot = vraie fin) au lieu de celui, premature, de WinPE.
            last_dep = session.exec(
                select(DeploymentEvent)
                .where(DeploymentEvent.mac == clean_mac, DeploymentEvent.status == "deployed")
                .order_by(DeploymentEvent.timestamp.desc())
            ).first()
            if last_dep:
                last_dep.timestamp = datetime.now(timezone.utc)
                session.add(last_dep)
            else:
                _record_deploy_event(session, machine, status)
        session.add(machine)
        # Récupère le webhook de l'org avant le commit pour éviter session expirée
        webhook_url = ""
        if status_changed and status in ("deployed", "failed") and machine.organization_id:
            org = session.get(Organization, machine.organization_id)
            if org:
                webhook_url = org.webhook_url
        machine_snapshot = machine  # référence avant commit
        session.commit()
    background_tasks.add_task(
        manager.broadcast,
        {"mac": clean_mac, "status": status, "deployed_at": deployed_at},
    )
    if webhook_url:
        background_tasks.add_task(_send_webhook, webhook_url, machine_snapshot, status)
    # Déploiement terminé → crée/maj l'hôte dans Zabbix (bon proxy + inventaire).
    # En tâche de fond : un appel d'API lent ou en échec ne doit pas retarder la
    # réponse à la machine, ni casser le déploiement. Idempotent (posté 2× à la fin).
    if status == "deployed":
        background_tasks.add_task(_zabbix_register_machine, clean_mac)
    return {"detail": "Statut mis à jour"}


def _marquer_deploye(session: Session, machine: Machine) -> str:
    """Ce que veut dire « déployé », qu'il soit annoncé par la machine ou déclaré
    à la main : date de fin et adaptateur libéré. Renvoie la date (ISO)."""
    machine.deployed_at = datetime.now(timezone.utc)
    # OUBLI DU DONGLE : l'adaptateur USB-Ethernet n'a servi qu'à ce déploiement.
    # On le libère dès la fin pour qu'il puisse être déclaré sur la machine
    # suivante sans conflit (l'index unique refuserait un doublon). L'identité
    # du poste reste intacte : elle tient à `mac` et `hw_serial`.
    if machine.deploy_mac:
        _append_log_line(
            session, machine.mac, machine.deploy_log_run,
            _stamp(f"Adaptateur {machine.deploy_mac} libere : "
                   f"reutilisable sur une autre machine"),
        )
        machine.deploy_mac = None
    return machine.deployed_at.isoformat()


# Ce qu'un opérateur peut déclarer à la main. « deploying » est exclu : il
# rouvrirait la fenêtre où les scripts (compte de jonction AD, Wi-Fi…) sont
# servis sans authentification, pour rien. « pending » = bouton Redéployer.
STATUTS_FORCABLES = {"failed", "deployed"}

# Raison de « À traiter » côté écran (filtresMachines.ts) pour une fiche déployée
# sans smoke tests : une fin déclarée à la main n'en aura jamais.
RAISON_PREMIER_DEMARRAGE = "premier démarrage inachevé"


class StatutForce(SQLModel):
    statut: str
    motif: str


@app.post("/machines/{mac}/forcer-statut")
def forcer_statut(mac: str, body: StatutForce, background_tasks: BackgroundTasks,
                  current_user: User = Depends(get_current_user)):
    """Déclarer à la main qu'un déploiement a échoué ou qu'il est fini.

    Pour les fiches qu'aucune machine ne mettra plus à jour : PC muet resté
    « en cours », PC bien installé dont la fin n'est jamais arrivée. Le motif
    est obligatoire : il va dans le journal de déploiement de la fiche (là où
    le prochain lecteur cherchera) et dans le journal d'audit. « Déployé » a les
    suites d'une vraie fin (supervision Zabbix, webhook de l'organisation).
    """
    clean_mac = validate_mac(mac)
    statut = body.statut
    if statut not in STATUTS_FORCABLES:
        raise HTTPException(status_code=422, detail=(
            "Seuls « échec » et « déployé » se déclarent à la main "
            "(« en attente » = bouton Redéployer)."))
    motif = " ".join(body.motif.split())
    if len(motif) < 5:
        raise HTTPException(status_code=422, detail="Motif obligatoire : dites en une phrase pourquoi.")
    if len(motif) > 500:
        raise HTTPException(status_code=422, detail="Motif trop long (500 caractères au plus).")
    deployed_at = None
    webhook_url = ""
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        ancien = machine.status
        if ancien == statut:
            raise HTTPException(status_code=409, detail="La fiche a déjà ce statut.")
        libelle = "DEPLOYE" if statut == "deployed" else "ECHEC"
        _append_log_line(session, clean_mac, _current_run(session, clean_mac), _stamp(
            f"Statut force a {libelle} par {current_user.email} (etait {ancien}) : {motif}"))
        machine.status = statut
        if statut == "deployed":
            deployed_at = _marquer_deploye(session, machine)
            # Aucun smoke test ne viendra : sans ça, la fiche reviendrait dans
            # « À traiter » au bout de 3 h pour « premier démarrage inachevé »,
            # alors qu'un opérateur vient justement de dire que c'est fini.
            machine.acquitte_raison = RAISON_PREMIER_DEMARRAGE
            machine.acquitte_note = f"Fin déclarée à la main : {motif}"
            machine.acquitte_par = current_user.email
            machine.acquitte_le = _utc_naif()
        _record_deploy_event(session, machine, statut)
        _log(session, current_user, "force_status", target_mac=clean_mac,
             details={"ancien": ancien, "nouveau": statut, "motif": motif})
        if machine.organization_id:
            org = session.get(Organization, machine.organization_id)
            if org:
                webhook_url = org.webhook_url
        session.add(machine)
        session.commit()
        session.refresh(machine)
        snapshot = machine
    background_tasks.add_task(manager.broadcast,
                              {"mac": clean_mac, "status": statut, "deployed_at": deployed_at})
    if webhook_url:
        background_tasks.add_task(_send_webhook, webhook_url, snapshot, statut)
    if statut == "deployed":
        # Une VM Windows doit redémarrer sur son disque, plus sur WinPE.
        background_tasks.add_task(_orienter_boot_vm_windows, clean_mac, False)
        background_tasks.add_task(_zabbix_register_machine, clean_mac)
    return {"mac": clean_mac, "status": statut}


class RemplacementMateriel(SQLModel):
    nouvelle_mac: str


@app.post("/machines/{mac}/remplacer-materiel")
def remplacer_materiel(mac: str, body: RemplacementMateriel, current_user: User = Depends(require_admin)):
    """La fiche passe à un autre PC (ancien grillé, changé de modèle...).

    La MAC est la clé de toute l'API et du journal : on ne la modifiait qu'en
    base, à la main (PCWS076, 27/11). Ici, en une transaction : la fiche, son
    journal de déploiement, son historique et sa capture suivent la nouvelle
    MAC ; l'inventaire matériel et le pack de pilotes, qui décrivaient l'ancien
    PC, sont vidés (sinon les pilotes seraient choisis pour l'ancien modèle).
    Le journal d'audit n'est PAS réécrit : l'entrée du remplacement cite
    l'ancienne MAC. Il reste à cliquer « Redéployer ».
    """
    ancienne = validate_mac(mac)
    nouvelle = validate_mac(body.nouvelle_mac)
    if nouvelle == ancienne:
        raise HTTPException(status_code=422, detail="C'est déjà la MAC de cette fiche.")
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == ancienne)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        if machine.hypervisor_id is not None:
            raise HTTPException(status_code=422, detail=(
                "Une VM n'a pas de matériel à remplacer : sa MAC appartient à l'hyperviseur."))
        if machine.status == "deploying":
            raise HTTPException(status_code=409, detail=(
                "Déploiement en cours : attendez la fin (ou l'échec) avant de changer de PC."))
        autre = session.exec(select(Machine).where(
            (Machine.mac == nouvelle) | (Machine.deploy_mac == nouvelle))).first()
        if autre:
            raise HTTPException(status_code=409, detail=(
                f"Cette MAC est déjà utilisée par la fiche {autre.hostname}"
                f"{' (adaptateur USB)' if autre.deploy_mac == nouvelle else ''}."))
        if session.get(CaptureJob, nouvelle):
            raise HTTPException(status_code=409, detail="Une capture existe déjà pour cette MAC.")

        inventaire = {k: getattr(machine, k) for k in (
            "hw_serial", "hw_model", "hw_sysid", "hw_cpu", "hw_ram_gb", "hw_disk_gb", "hw_disk_type")}
        details = {"ancienne_mac": ancienne, "nouvelle_mac": nouvelle,
                   "ancien_materiel": {k: v for k, v in inventaire.items() if v},
                   "ancien_pack_pilotes": machine.driver_pack_id}

        for table in (DeployLogLine, DeploymentEvent):
            for ligne in session.exec(select(table).where(table.mac == ancienne)).all():
                ligne.mac = nouvelle
                session.add(ligne)
        capture = session.get(CaptureJob, ancienne)
        if capture:
            # Clé primaire : on recrée la ligne sous la nouvelle MAC.
            donnees = capture.model_dump()
            donnees["mac"] = nouvelle
            session.delete(capture)
            session.flush()
            session.add(CaptureJob(**donnees))

        machine.mac = nouvelle
        for k, v in inventaire.items():
            setattr(machine, k, 0 if isinstance(v, int) else "")
        machine.driver_pack_id = None
        machine.ip_constatee = ""
        machine.ip_constatee_at = None
        session.add(machine)
        _log(session, current_user, "replace_hardware", target_mac=nouvelle, details=details)
        session.commit()

    # Caches en mémoire indexés par MAC : rien ne doit rester sous l'ancienne.
    for cache in (_deploy_progress, _capture_jobs, _bail_a_l_envoi, _installeur_derniere):
        cache.pop(ancienne, None)
    return {"mac": nouvelle, "ancienne_mac": ancienne}


@app.get("/tableau/en-ce-moment", dependencies=[Depends(get_current_user)])
def tableau_en_ce_moment():
    """Ce qui se passe en ce moment sur tout le parc (tour UX D1, 04/12) : la page
    qu'on garde ouverte pendant une série de déploiements.

    - en_cours : WinPE (« deploying ») ou premier démarrage (déployée, sans
      compte rendu, depuis moins de 3 h), avec l'étape et la dernière ligne ;
    - terminees : déployées ou en échec depuis moins de 24 h ;
    - en_attente : prêtes, en attente d'un démarrage sur le réseau.

    Les durées partent de la dernière ligne de journal, horodatée en UTC.
    `deployed_at`, elle, est stockée à l'heure locale du serveur : la fenêtre
    de 24 h la compare donc à l'heure locale."""
    maintenant_local = datetime.now()
    with Session(engine) as session:
        orgs = {o.id: o.name for o in session.exec(select(Organization)).all()}
        profils = {p.id: p.name for p in session.exec(select(Profile)).all()}
        machines = session.exec(select(Machine)).all()

        def lignes(m: Machine, n: int) -> list[DeployLogLine]:
            return list(session.exec(
                select(DeployLogLine)
                .where(DeployLogLine.mac == m.mac, DeployLogLine.run == m.deploy_log_run)
                .order_by(DeployLogLine.id.desc()).limit(n)).all())

        def sans_heure(ligne: str) -> str:
            return re.sub(r"^\[\d{2}:\d{2}:\d{2}\]\s*", "", ligne).strip()

        def base(m: Machine) -> dict:
            return {"mac": m.mac, "hostname": m.hostname, "os": m.os,
                    "client": orgs.get(m.organization_id) or m.client or "",
                    "profil": profils.get(m.profile_id, "")}

        en_cours, terminees, en_attente = [], [], []
        for m in machines:
            premier_demarrage = (m.status == "deployed" and not m.smoke_status and m.deployed_at
                                 and maintenant_local - m.deployed_at.replace(tzinfo=None) <= timedelta(hours=3))
            if m.status == "deploying" or premier_demarrage:
                dernieres = lignes(m, 200)
                etape = next((sans_heure(l.line).strip("= ").strip() for l in dernieres
                              if "=== Etape" in l.line or "=== Étape" in l.line), "")
                derniere = dernieres[0] if dernieres else None
                en_cours.append({**base(m),
                    "phase": "premier_demarrage" if premier_demarrage else "winpe",
                    "progression": _deploy_progress.get(m.mac),
                    "etape": etape,
                    "derniere_ligne": sans_heure(derniere.line) if derniere else "",
                    "derniere_nouvelle": derniere.timestamp.replace(tzinfo=timezone.utc).isoformat() if derniere else None})
            elif m.status == "pending":
                en_attente.append(base(m))
            elif m.status == "deployed" and m.deployed_at and maintenant_local - m.deployed_at.replace(tzinfo=None) <= timedelta(hours=24):
                try:
                    echecs = [t.get("name", "") for t in json.loads(m.smoke_results or "[]") if not t.get("ok")]
                except (ValueError, AttributeError):
                    echecs = []
                terminees.append({**base(m), "issue": "deployee", "tests_en_echec": echecs,
                                  "le": m.deployed_at.isoformat()})
            elif m.status == "failed":
                derniere = lignes(m, 1)
                if derniere and datetime.now(timezone.utc) - derniere[0].timestamp.replace(tzinfo=timezone.utc) <= timedelta(hours=24):
                    terminees.append({**base(m), "issue": "echec", "tests_en_echec": [],
                                      "cause": sans_heure(derniere[0].line),
                                      "le_utc": derniere[0].timestamp.replace(tzinfo=timezone.utc).isoformat()})
        en_cours.sort(key=lambda x: x["derniere_nouvelle"] or "", reverse=True)
        terminees.sort(key=lambda x: x.get("le") or x.get("le_utc") or "", reverse=True)
        en_attente.sort(key=lambda x: x["hostname"])
        return {"en_cours": en_cours, "terminees": terminees, "en_attente": en_attente}


@app.get("/machines/{mac}/controles", dependencies=[Depends(get_current_user)])
def get_machine_controles(mac: str):
    """Les contrôles de fin d'installation (smoke tests) d'une machine, en détail.

    La liste des machines n'en donne que les NOMS en échec : la fiche affichait
    donc « Alertes détectées » sans pouvoir dire lesquelles, ni avec quel détail
    (tour UX du 04/12, F2). Lecture seule."""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if not machine:
            raise HTTPException(status_code=404, detail="Machine introuvable")
        try:
            brut = json.loads(machine.smoke_results or "[]")
        except ValueError:
            brut = []
        tests = [{"name": str(t.get("name", "")), "ok": bool(t.get("ok")), "detail": str(t.get("detail") or "")}
                 for t in brut if isinstance(t, dict)]
        return {"statut": machine.smoke_status or "", "tests": tests}


@app.get("/machines/{mac}/history", dependencies=[Depends(get_current_user)])
def get_machine_history(mac: str):
    """Retourne les 20 derniers événements de déploiement pour une machine."""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        events = session.exec(
            select(DeploymentEvent)
            .where(DeploymentEvent.mac == clean_mac)
            .order_by(DeploymentEvent.timestamp.desc())
            .limit(20)
        ).all()
        return [
            {
                "id": e.id,
                "timestamp": e.timestamp.isoformat(),
                "status": e.status,
                "os": e.os,
                "profile_name": e.profile_name,
                "hostname": e.hostname,
            }
            for e in events
        ]


@app.post("/machines/{mac}/deploy-progress")
@limiter.limit("60/minute")
async def report_deploy_progress(request: Request, mac: str, p: int, jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """Appelé par WinPE à chaque étape pour mettre à jour la progression DISM."""
    clean_mac = validate_mac(mac)
    _controler_jeton_mac(clean_mac, jeton, "deploy-progress")
    progress = max(0, min(100, p))
    _deploy_progress[clean_mac] = progress
    await manager.broadcast({"mac": clean_mac, "dism_progress": progress})
    return {"ok": True}


def _a_un_lecteur_cloudinit(config: dict) -> bool:
    """Cette config de VM Proxmox porte-t-elle deja un lecteur cloud-init ?

    On balaie toutes les valeurs plutot que le seul `ide2` : le lecteur peut vivre
    sur n'importe quel emplacement IDE/SATA/SCSI selon la main qui a fabrique le
    template, et un doublon a un autre emplacement casserait tout autant.
    """
    return any("cloudinit" in str(v) for v in config.values())


def _open_new_deploy_run(machine: Machine) -> None:
    """Repasse une machine en attente et ouvre un nouveau journal de déploiement.

    À appeler PARTOUT où une machine retourne en "pending" — le statut est remis à
    zéro depuis quatre endroits (rapport de la machine, redeploy-now, lot, capture),
    et un seul qui incrémenterait le compteur suffirait à mélanger les journaux de
    deux tentatives.
    """
    machine.status = "pending"
    machine.deploy_log_run += 1
    # Les résultats de l'installation précédente ne décrivent pas celle-ci — et
    # leur absence marque la fenêtre où le premier démarrage peut encore venir
    # chercher son script (cf. _exiger_fenetre_de_deploiement).
    machine.smoke_status = ""
    # Nouveau déploiement, nouveau jeton — mais l'ancien n'est PAS effacé : la
    # machine le présente une dernière fois, il est vérifié, puis remplacé dans le
    # script servi. L'effacer laissait n'importe qui se faire remettre le suivant.
    machine.jeton_renouveler = True
    # Un souci acquitté décrivait l'installation précédente : s'il se reproduit,
    # c'est un nouveau souci, qu'on doit revoir.
    _effacer_acquittement(machine)
    _deploy_progress.pop(machine.mac, None)


def _effacer_acquittement(machine: Machine) -> None:
    machine.acquitte_raison = ""
    machine.acquitte_note = ""
    machine.acquitte_par = ""
    machine.acquitte_le = None


FENETRE_APRES_INSTALLATION = timedelta(hours=24)
FENETRE_APRES_ECHEC = timedelta(days=7)


def _fenetre_ouverte(session: Session, machine: Machine) -> bool:
    try:
        _exiger_fenetre_de_deploiement(session, machine)
        return True
    except HTTPException:
        return False


# Appels sans jeton déjà consignés, par (MAC, déploiement) : un agent qui réessaie
# toutes les 10 s ne doit pas noyer le journal d'audit.
_sans_jeton_signales: set = set()


def _controler_jeton(session: Session, machine: Machine, presente: Optional[str], route: str) -> None:
    """Un appel de machine : jeton juste = accepté ; faux = 403, toujours ; absent
    = accepté et consigné en transition, 403 en mode obligatoire (cf. jetons.py).
    À appeler AVANT toute modification : il peut valider la session."""
    if presente:
        if jetons.correspond(presente, machine.jeton_hash):
            return
        _log_systeme(session, "jeton_refuse", target_mac=machine.mac, details={"route": route})
        session.commit()
        raise HTTPException(status_code=403, detail="Jeton de machine invalide.")
    if jetons.obligatoire() or machine.jeton_exige:
        raise HTTPException(status_code=403, detail=(
            "Jeton de machine requis : cette machine doit présenter le jeton reçu "
            "dans son script de déploiement."))
    cle = (machine.mac, machine.deploy_log_run)
    if cle not in _sans_jeton_signales:
        _sans_jeton_signales.add(cle)
        _log_systeme(session, "appel_sans_jeton", target_mac=machine.mac, details={"route": route})
        session.commit()


def _controler_jeton_mac(clean_mac: str, presente: Optional[str], route: str) -> None:
    """`_controler_jeton` pour un rappel qui ne charge pas encore la machine. Une
    MAC inconnue passe : chaque route traite déjà ce cas à sa façon (404, ligne de
    journal rangée à part…)."""
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if machine:
            _controler_jeton(session, machine, presente, route)


def _jeton_pour_script(session: Session, machine: Machine, presente: Optional[str], route: str) -> str:
    """Le jeton à inscrire dans le script servi ; « » = aucun (transition).

    - aucun jeton encore : on en remet un (remise unique) ;
    - jeton présenté et juste : servi tel quel — ou, si un redéploiement l'a marqué
      à renouveler, REMPLACÉ par un neuf, remis dans le script ;
    - jeton présenté mais faux : refusé… sauf pendant un renouvellement d'une
      machine qui n'exige pas le sien (un poste réinstallé a pu perdre son
      fichier) : remise unique, comme au premier jour, et consignée ;
    - pas de jeton : refusé si la machine l'exige, sinon transition (consigné)
      — ou remise unique pendant un renouvellement."""
    def remettre() -> str:
        clair, machine.jeton_hash = jetons.nouveau()
        machine.jeton_renouveler = False
        session.add(machine)
        session.commit()
        return clair

    if not machine.jeton_hash:
        return remettre()
    juste = bool(presente) and jetons.correspond(presente, machine.jeton_hash)
    if juste:
        return remettre() if machine.jeton_renouveler else presente
    if machine.jeton_renouveler and not machine.jeton_exige and not jetons.obligatoire():
        _log_systeme(session, "jeton_remis_au_redeploiement", target_mac=machine.mac,
                     details={"route": route, "jeton_presente": bool(presente)})
        return remettre()
    _controler_jeton(session, machine, presente, route)   # 403, ou transition consignée
    return ""


def _exiger_fenetre_de_deploiement(session: Session, machine: Machine) -> None:
    """Refuse de servir un script de déploiement hors du déploiement lui-même.

    Ces scripts portent en clair le compte de jonction au domaine, le mot de
    passe BIOS, le Wi-Fi… et sont servis sans authentification, à qui connaît une
    MAC — qui n'a rien de secret : elle circule sur le réseau local et figure sur
    l'étiquette du poste. Ils restaient servis À VIE : le 18/09, le script d'un PC
    déployé le 07/07 sortait encore, identifiants compris.

    Ouverte tant que la fiche attend ou se déploie ; après un échec, le temps de
    relancer à la main ; et juste après une installation PXE, dont l'installeur
    se déclare « deployed » AVANT que le premier démarrage ne vienne chercher son
    script — la vraie fin, ce sont les résultats des smoke tests, postés en
    dernier. Au-delà, un redéploiement rouvre la fenêtre.
    """
    maintenant = datetime.now(timezone.utc)
    utc = lambda d: d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)
    if machine.status in ("pending", "deploying"):
        return
    if machine.status == "failed":
        derniere = session.exec(select(func.max(DeploymentEvent.timestamp))
                                .where(DeploymentEvent.mac == machine.mac)).one()
        if derniere and maintenant - utc(derniere) < FENETRE_APRES_ECHEC:
            return
    if (machine.status == "deployed" and not machine.smoke_status and machine.deployed_at
            and maintenant - utc(machine.deployed_at) < FENETRE_APRES_INSTALLATION):
        return
    raise HTTPException(status_code=410, detail=(
        "Déploiement terminé : ce script n'est plus servi. Redéployer la machine "
        "depuis OSIRIS pour le rejouer."))


def _stamp(msg: str) -> str:
    """Horodate une ligne de journal, à l'heure LOCALE du serveur.

    La ligne est du texte affiché tel quel à l'exploitant : en UTC, elle avait
    une heure de retard sur sa montre (« tu as perdu le contact à 13:27 ? je
    mangeais », 01/12). Les horodatages en base, eux, restent en UTC."""
    return f"[{datetime.now().astimezone().strftime('%H:%M:%S')}] {msg}"


def _current_run(session: Session, clean_mac: str) -> int:
    """Numéro du déploiement en cours pour cette MAC.

    Porté par la fiche machine ; les lignes postées par une MAC inconnue (machine
    supprimée en plein déploiement, par exemple) atterrissent dans le run 1 plutôt
    que d'être perdues.
    """
    machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
    return machine.deploy_log_run if machine else 1


def _append_log_line(session: Session, clean_mac: str, run: int, line: str) -> None:
    """Ajoute une ligne au journal, en s'arrêtant net au-delà du plafond.

    N'appelle pas `commit()` : la ligne part avec la transaction de l'appelant.
    """
    written = session.exec(
        select(func.count()).select_from(DeployLogLine)
        .where(DeployLogLine.mac == clean_mac, DeployLogLine.run == run)
    ).one()
    if written > DEPLOY_LOG_MAX_LINES:
        return
    if written == DEPLOY_LOG_MAX_LINES:
        line = _stamp(f"journal tronque : plus de {DEPLOY_LOG_MAX_LINES} lignes "
                      f"pour ce deploiement")
    session.add(DeployLogLine(mac=clean_mac, run=run, line=line))


@app.post("/machines/{mac}/log")
@limiter.limit("120/minute")
async def append_deploy_log(request: Request, mac: str, msg: str, jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """Appelé par WinPE et le firstboot pour envoyer une ligne de log en temps réel."""
    clean_mac = validate_mac(mac)
    _controler_jeton_mac(clean_mac, jeton, "log")
    line = _stamp(msg)
    with Session(engine) as session:
        _append_log_line(session, clean_mac, _current_run(session, clean_mac), line)
        session.commit()
    await manager.broadcast({"mac": clean_mac, "log_line": line})
    return {"ok": True}


# ── Suivi de l'installeur Ubuntu (subiquity) ──────────────────────────────────
# Entre « deploying » et le premier démarrage, l'installeur travaillait ~16 min
# sans rien dire à OSIRIS : le journal restait muet, et un blocage ne se
# distinguait pas d'une installation lente. L'autoinstall lui fait désormais
# envoyer ses événements ici (`reporting: webhook`) ; on n'en garde que les
# étapes, traduites quand on les connaît, et les échecs.
# Liste BLANCHE, établie sur le premier vrai passage (PCWS116, 01/12) : tout
# ce qui commence par « subiquity/ » faisait ~100 lignes (cartes réseau,
# chaque partition, chaque commande de fin). On ne garde que les grandes
# étapes, dans l'ordre où elles arrivent ; le reste est ignoré, sauf un échec.
_INSTALLEUR_ETAPES = {
    "partitioning": "partitionnement et chiffrement du disque",
    "extract": "copie du systeme sur le disque",
    "curthooks": "configuration du systeme installe",
}
_INSTALLEUR_DESCRIPTIONS = [
    (re.compile(r"^installing system$", re.I), "debut de l'installation du systeme"),
    (re.compile(r"^installing kernel$", re.I), "installation du noyau"),
    (re.compile(r"^installing grub", re.I), "installation du chargeur de demarrage"),
    (re.compile(r"^final system configuration$", re.I), "configuration finale"),
    (re.compile(r"^installing ubuntu-desktop", re.I), "installation du bureau Ubuntu (environ 6 min)"),
    (re.compile(r"^installing language-pack", re.I), "installation des traductions"),
    (re.compile(r"^installing (cryptsetup|systemd-cryptsetup|tpm2-tools)$", re.I),
     "outils de chiffrement du disque"),
    (re.compile(r"security updates", re.I), "mises a jour de securite (quelques minutes)"),
]
_installeur_derniere: dict[str, str] = {}


def _ligne_installeur(ev: dict) -> Optional[str]:
    """La ligne de journal pour un événement de l'installeur, ou None (ignoré).

    Gardés : les grandes étapes connues (liste blanche ci-dessus) et tout échec."""
    nom = str(ev.get("name") or "")
    desc = " ".join(str(ev.get("description") or "").split())[:200]
    if ev.get("event_type") == "finish" and str(ev.get("result") or "").upper() == "FAIL":
        return f"Installeur : ECHEC - {desc or nom}"
    if ev.get("event_type") != "start" or not nom.startswith("subiquity/") or not desc:
        return None
    m = re.search(r"curtin install (\w+) step", desc)
    if m:
        texte = _INSTALLEUR_ETAPES.get(m.group(1))
        return f"Installeur : {texte}" if texte else None
    for motif, texte in _INSTALLEUR_DESCRIPTIONS:
        if motif.search(desc):
            return f"Installeur : {texte}"
    return None


@app.post("/machines/{mac}/installeur")
@limiter.limit("600/minute")
async def evenement_installeur(request: Request, mac: str,
                               jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """Événement de l'installeur Ubuntu (webhook de subiquity, cf. user-data.j2).

    Même règle que les autres rappels de l'installeur (statut) : il ne porte pas
    de jeton, accepté en transition. Une MAC inconnue est ignorée."""
    clean_mac = validate_mac(mac)
    _controler_jeton_mac(clean_mac, jeton, "installeur")
    try:
        ev = await request.json()
    except ValueError:
        return {"ok": False}
    if not isinstance(ev, dict):
        return {"ok": False}
    logging.getLogger("osiris.installeur").info("%s : %s %s %s", clean_mac, ev.get("event_type"),
                ev.get("name"), str(ev.get("description") or "")[:120])
    ligne = _ligne_installeur(ev)
    # Une étape répétée (subiquity relance certaines) ne fait qu'une ligne.
    if not ligne or _installeur_derniere.get(clean_mac) == ligne:
        return {"ok": True}
    with Session(engine) as session:
        if not session.exec(select(Machine).where(Machine.mac == clean_mac)).first():
            return {"ok": True}
        _installeur_derniere[clean_mac] = ligne
        line = _stamp(ligne)
        _append_log_line(session, clean_mac, _current_run(session, clean_mac), line)
        session.commit()
    await manager.broadcast({"mac": clean_mac, "log_line": line})
    return {"ok": True}


@app.get("/machines/{mac}/logs", dependencies=[Depends(get_current_user)])
def get_deploy_logs(mac: str):
    """Journal du déploiement EN COURS — celui qu'affiche le terminal live."""
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        lines = session.exec(
            select(DeployLogLine)
            .where(DeployLogLine.mac == clean_mac,
                   DeployLogLine.run == _current_run(session, clean_mac))
            .order_by(DeployLogLine.id)
        ).all()
        return {"logs": [entry.line for entry in lines]}


@app.get("/machines/{mac}/logs.txt", dependencies=[Depends(get_current_user)])
def download_deploy_logs(mac: str):
    """Journal complet en texte brut, TOUS déploiements confondus.

    C'est la réponse à la demande d'origine : récupérer la console de déploiement
    dans un .txt, la fenêtre WinPE disparaissant avec le reboot de la machine. On
    sert l'historique entier et pas seulement le déploiement courant — sur une
    machine qu'on a dû reprendre plusieurs fois, c'est la comparaison entre les
    tentatives qui a de la valeur.
    """
    clean_mac = validate_mac(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        lines = session.exec(
            select(DeployLogLine)
            .where(DeployLogLine.mac == clean_mac)
            .order_by(DeployLogLine.run, DeployLogLine.id)
        ).all()

    hostname = machine.hostname if machine else clean_mac
    body, run = [f"# OSIRIS — journal de déploiement de {hostname} ({clean_mac})"], None
    for entry in lines:
        if entry.run != run:
            run = entry.run
            # Colonne en UTC (naïve) ; affichée à l'heure locale, comme les lignes.
            debut = entry.timestamp.replace(tzinfo=timezone.utc).astimezone()
            body.append(f"\n--- Déploiement n°{run} — {debut:%Y-%m-%d %H:%M:%S %Z} ---")
        body.append(entry.line)
    if not lines:
        body.append("\n(aucune ligne enregistrée)")

    return Response(
        content="\n".join(body) + "\n",
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition":
                 f'attachment; filename="osiris-{hostname}-{clean_mac}.txt"'},
    )


def _ip_to_mac(ip: str) -> Optional[str]:
    """Résout une IP en MAC via les leases dnsmasq."""
    leases_file = "/var/lib/misc/dnsmasq.leases"
    try:
        with open(leases_file) as f:
            for line in f:
                parts = line.strip().split()
                if len(parts) >= 3 and parts[2] == ip:
                    return parts[1].replace(":", "").replace("-", "").lower()
    except FileNotFoundError:
        pass
    return None


def _mac_from_serial(serial: str) -> Optional[str]:
    """Résout un numéro de série SMBIOS en MAC de la machine enregistrée."""
    clean = (serial or "").strip()
    if not clean:
        return None
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.hw_serial == clean)).first()
    return machine.mac if machine else None


def _mac_from_wire_mac(wire_mac: Optional[str]) -> Optional[str]:
    """Résout la MAC vue sur le réseau en MAC CANONIQUE de la machine enregistrée.

    La MAC vue par le DHCP est celle de l'adaptateur USB-Ethernet quand il y en a un,
    et celle du PC sinon. On cherche donc d'abord dans `deploy_mac` (l'adaptateur
    explicitement déclaré pour ce déploiement, donc l'indication la plus précise),
    puis dans `mac` (déploiement sans adaptateur : la MAC vue EST celle du PC).

    Renvoie toujours `machine.mac` : c'est cette valeur qui est gravée dans les scripts
    générés et qui sert de clé à tous les endpoints /machines/{mac}/... . Le reste de
    la chaîne n'a donc jamais à connaître l'existence du dongle.
    """
    if not wire_mac:
        return None
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.deploy_mac == wire_mac)).first()
        if not machine:
            machine = session.exec(select(Machine).where(Machine.mac == wire_mac)).first()
    return machine.mac if machine else None


def _winpe_a_rappele(mac: str, background_tasks: BackgroundTasks) -> None:
    """WinPE vient de rappeler : on désarme la surveillance et on le dit.

    Si la surveillance avait déjà conclu à l'échec (WinPE très lent), le PC prouve
    le contraire : la fiche repasse en cours, le déploiement continue."""
    _bail_a_l_envoi.pop(mac, None)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == mac)).first()
        if not machine:
            return
        lignes = []
        if machine.status == "failed":
            machine.status = "deploying"
            _record_deploy_event(session, machine, "deploying")
            lignes.append(_stamp("WinPE a finalement rappelé OSIRIS : le déploiement "
                                 "reprend, l'échec signalé plus haut est levé."))
            background_tasks.add_task(manager.broadcast, {
                "mac": mac, "status": "deploying", "deployed_at": None})
        elif machine.winpe_envoye_le is not None:
            lignes.append(_stamp("WinPE a démarré et a rappelé OSIRIS."))
        if not lignes and machine.winpe_envoye_le is None:
            return
        machine.winpe_envoye_le = None
        for l in lignes:
            _append_log_line(session, mac, machine.deploy_log_run, l)
            background_tasks.add_task(manager.broadcast, {"mac": mac, "log_line": l})
        session.add(machine)
        session.commit()


@app.get("/boot-winpe/startnet.cmd")  # sous /boot* : servi en HTTP par le proxy
def get_winpe_startnet():
    """startnet.cmd que wimboot dépose dans X:\\Windows\\System32, à la place de
    celui gravé dans boot.wim lors de l'import de l'ISO (juillet 2026 pour l'image
    en service). Même générateur que l'import (worker._make_startnet_cmd) : une
    correction du script vaut dès le démarrage PXE suivant."""
    from worker import _make_startnet_cmd
    return Response(content=_make_startnet_cmd(), media_type="text/plain")


@app.get("/boot-diagnostic/{nom}")  # sous /boot* : servi en HTTP par le proxy, comme /boot
def get_winpe_diagnostic(nom: str):
    """Fichiers du démarrage WinPE pas à pas, en fins de ligne Windows."""
    if nom not in _WINPE_PASAPAS:
        raise HTTPException(status_code=404)
    return Response(content=_WINPE_PASAPAS[nom].replace("\n", "\r\n"),
                    media_type="text/plain")


@app.get("/winpe-auto")
def get_winpe_script_auto(request: Request, background_tasks: BackgroundTasks,
                          serial: str = "", sysid: str = ""):
    """Identifie la machine et retourne son script de déploiement.

    Trois voies, dans cet ordre :
      1. le numéro de série SMBIOS remonté par WinPE — identité STABLE, attachée à
         la machine elle-même ;
      2. à défaut, IP source → MAC (baux dnsmasq) → `deploy_mac` : l'adaptateur
         USB-Ethernet explicitement déclaré sur la fiche pour ce déploiement ;
      3. à défaut, cette même MAC comparée à `mac` : déploiement sans adaptateur,
         la MAC vue sur le réseau est directement celle du PC (cas historique).

    Le série prime car la MAC n'identifie plus la machine dès qu'on passe par un
    adaptateur USB-Ethernet : le firmware peut présenter la MAC système (option
    'MAC Address Pass Through') tandis que WinPE présente la MAC gravée de
    l'adaptateur, et un même adaptateur sert à déployer plusieurs machines.
    """
    client_ip = (
        request.headers.get("X-Real-IP")
        or request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        or request.client.host
    )
    mac = _mac_from_serial(serial) or _mac_from_wire_mac(_ip_to_mac(client_ip))
    if not mac:
        detail = f"serie {serial!r} inconnue et IP {client_ip} absente des baux DHCP" \
            if serial.strip() else f"IP {client_ip} inconnue dans les leases DHCP"
        return Response(
            content=f"echo [OSIRIS] Machine non identifiee : {detail}\r\npause\r\nexit /b 1",
            media_type="text/plain", status_code=404,
        )
    # Tant qu'un job de capture existe pour cette MAC (quel que soit son statut -
    # waiting, capturing, ou meme failed suite a une tentative interrompue), on
    # reste en mode capture. Ne JAMAIS retomber sur le deploiement normal, qui
    # repartitionnerait le disque de la machine de reference. La seule sortie du
    # mode capture est la suppression explicite du job (bouton dans l'UI).
    _winpe_a_rappele(mac, background_tasks)
    # Identifiant matériel : mémorisé dès WinPE, donc disponible pour choisir le
    # pack de pilotes de CE déploiement — pas seulement du suivant.
    if sysid.strip():
        with Session(engine) as session:
            machine = session.exec(select(Machine).where(Machine.mac == mac)).first()
            if machine and machine.hw_sysid != sysid.strip():
                machine.hw_sysid = sysid.strip()[:100]
                session.add(machine)
                session.commit()

    if mac in _capture_jobs:
        # Capture déjà faite : la refaire écraserait l'image rangée par une copie
        # du même disque, en boucle à chaque redémarrage sur WinPE.
        if _capture_jobs[mac].get("status") == "done":
            return Response(content=(
                f"echo [OSIRIS] Capture deja terminee pour {mac} ({_capture_jobs[mac]['wim_name']}).\r\n"
                "echo [OSIRIS] Pour en refaire une : supprimer la capture dans OSIRIS, puis la reenregistrer.\r\n"
                "pause\r\nexit /b 0"), media_type="text/plain")
        return _build_capture_script(mac)
    return _build_winpe_script(mac)


def _build_winpe_script(mac: str) -> Response:
    """Construit le script CMD de déploiement pour une MAC donnée (normalisée)."""
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == mac)).first()
        if not machine:
            return Response(
                content=f"echo [OSIRIS] Machine {mac} inconnue\r\npause\r\nexit /b 1",
                media_type="text/plain", status_code=404,
            )
        # Garde-fou anti-réinstallation. La route /boot en pose déjà un (une machine
        # `deployed` repart sur son disque), mais il ne s'arme QUE si la MAC vue sur le
        # fil correspond à `Machine.mac` — ce que ni un adaptateur USB-Ethernet ni
        # l'option Dell « MAC Address Pass Through » ne garantissent. Dans ce cas WinPE
        # démarre par le repli « un déploiement est en attente » puis identifie CETTE
        # machine-ci par son numéro de série : sans ce test, on lui servirait un script
        # qui repartitionne le disque d'un poste déjà en production.
        # Redéployer reste possible : l'UI repasse explicitement la fiche en `pending`.
        if machine.status == "deployed":
            # 200 volontaire : `curl -sf` de startnet jette le corps d'une réponse >= 400
            # et retomberait sur le script générique « machine non reconnue », message
            # trompeur ici. On veut que l'opérateur lise la vraie raison à l'écran.
            return Response(
                content=(
                    f"echo [OSIRIS] {machine.hostname} est deja deployee - DEPLOIEMENT REFUSE.\r\n"
                    "echo [OSIRIS] Le disque n'a PAS ete modifie.\r\n"
                    "echo [OSIRIS] Pour la reinstaller : bouton Redeployer dans OSIRIS,\r\n"
                    "echo [OSIRIS] qui repasse la fiche en attente, puis redemarrer en PXE.\r\n"
                    "pause\r\nexit /b 1"
                ),
                media_type="text/plain",
            )
        # Garde-fou de système : WinPE n'installe que Windows. Une fiche Linux
        # peut l'atteindre par le repli « numéro de série » (MAC mal saisie sur la
        # fiche : vu le 27/11, un poste Ubuntu a reçu Windows). On refuse, sans
        # toucher au disque, et on dit pourquoi sur la fiche et à l'écran.
        if (machine.os or "").lower() != "windows":
            _append_log_line(session, mac, machine.deploy_log_run, _stamp(
                f"REFUS : WinPE a démarré mais la fiche est en {machine.os} — "
                "rien n'a été écrit sur le disque. Cause probable : la MAC de la "
                "fiche n'est pas celle que le PC présente au réseau (le PC a été "
                "reconnu par son numéro de série). Vérifier la MAC puis relancer."))
            session.commit()
            return Response(
                content=(
                    f"echo [OSIRIS] {machine.hostname} est une fiche {machine.os}, pas Windows - DEPLOIEMENT REFUSE.\r\n"
                    "echo [OSIRIS] Le disque n'a PAS ete modifie.\r\n"
                    "echo [OSIRIS] Verifier la MAC de la fiche dans OSIRIS puis redemarrer en PXE.\r\n"
                    "pause\r\nexit /b 1"
                ),
                media_type="text/plain",
            )
        profile = _resolve_profile(session, machine)

    with Session(engine) as img_session:
        win_img = img_session.exec(
            select(OsImage)
            .where(OsImage.os == "windows", OsImage.status == "ready")
            .order_by(OsImage.created_at.desc())
        ).first()

    if not win_img:
        return Response(
            content="echo [OSIRIS] Aucune image Windows disponible\r\npause\r\nexit /b 1",
            media_type="text/plain", status_code=503,
        )

    # Dossier de drivers a injecter (relatif au partage Z:) : le pack pret de ce
    # modele, ou rien (VM, ou aucun pack pret — cf. _resolve_driver_dir).
    driver_dir = _resolve_driver_dir(machine)

    # Poste physique sans pack pret : on dit POURQUOI dans le journal, et si le
    # catalogue connait son pack, on le telecharge pour le prochain de ce modele.
    sans_pack = ""
    if not driver_dir and not machine.proxmox_vm_id:
        modele = (machine.hw_sysid or machine.hw_model or "modele inconnu").strip()
        with Session(engine) as dsession:
            pack = _pack_au_catalogue(dsession, machine)
            if pack and _telecharger_pour_la_suite(pack):
                sans_pack = f"pack {pack.model or pack.model_key} en cours de telechargement pour le prochain deploiement"
            elif pack:
                sans_pack = f"pack {pack.model or pack.model_key} au catalogue, a telecharger depuis l onglet Pilotes"
            else:
                sans_pack = f"aucun pack au catalogue pour {modele}"

    # Pack marque "reseau seul" : on ne passe au template que la liste des pilotes
    # reseau (Class=Net, sans co-installeur), qu'il injectera un a un au lieu du
    # dossier entier — le pack complet fige la passe sysprep sur certains modeles
    # recents (cf. DriverPack.network_only). None = injection normale du dossier.
    net_driver_infs = None
    if driver_dir:
        with Session(engine) as dsession:
            pack = _resolve_driver_pack(dsession, machine)
            if pack and pack.network_only:
                net_driver_infs = _network_driver_infs(pack)

    profile_ctx = _profile_for_template(profile, session)
    valider_hostname(machine.hostname)
    locale = profile_ctx["locale"].replace("_", "-")[:5]
    content = jinja_env.get_template("winpe-deploy.cmd.j2").render(
        machine=machine,
        profile=profile_ctx,
        mac=mac,
        osiris_url=OSIRIS_BASE_URL,
        osiris_ip=OSIRIS_IP,
        win_index=profile_ctx["win_index"],
        locale=locale,
        driver_dir=driver_dir,
        net_driver_infs=net_driver_infs,
        est_vm=bool(machine.proxmox_vm_id),
        winpe_net_infs=[] if machine.proxmox_vm_id else _winpe_net_infs(),
        # Ecrit tel quel dans un .cmd (echo + URL curl) : un nom de modele peut porter
        # « & » (qui enchaine une AUTRE commande), « % » ou des parentheses. On ne
        # laisse passer qu'un jeu de caracteres sans effet pour cmd.
        sans_pack=re.sub(r"[^A-Za-z0-9 ._:-]", "", sans_pack),
    )
    return Response(content=content, media_type="text/plain")


def _pack_for_sysid(session: Session, sysid: str,
                    statuts: tuple = ("ready",)) -> Optional[DriverPack]:
    """Pack prêt (ou, avec `statuts`, simplement au catalogue) dont le catalogue
    revendique cet identifiant matériel.

    Les constructeurs publient un identifiant qui lève l'ambiguïté des noms
    commerciaux : chez Lenovo, un ThinkPad T15 est un Machine Type 20S6/20S7 et
    un T15**g** un 20UR/20US. Le MTM remonté par la machine ("20S6CTO1WW")
    commence par ce code — on compare donc sur le préfixe de 4 caractères.
    """
    sysid = (sysid or "").strip().lower()
    if not sysid:
        return None
    candidates = [sysid]
    if len(sysid) > 4:
        candidates.append(sysid[:4])   # MTM Lenovo -> Machine Type

    packs = session.exec(
        select(DriverPack)
        .where(DriverPack.status.in_(statuts), DriverPack.hw_ids != "")
        .order_by(DriverPack.os_code.desc())   # Windows11 avant Windows10
    ).all()
    for pack in packs:
        ids = {i for i in pack.hw_ids.split(",") if i}
        if ids & set(candidates):
            return pack
    return None


def _pack_for_model_name(session: Session, name: str,
                         statuts: tuple = ("ready",)) -> Optional[DriverPack]:
    """Pack pret dont le nom de modele correspond a celui remonte par la machine.

    Chez Dell et HP, le catalogue publie un CODE comme identifiant materiel (systemID
    "0cf9" chez Dell, SystemId de carte mere chez HP) alors que la machine remonte son
    NOM COMMERCIAL via Win32_ComputerSystemProduct.Name ("Dell Pro 14 Plus PB14250").
    Les deux ne se rencontrent jamais dans `hw_ids`, d'ou ce repli. Chez Lenovo la
    question ne se pose pas : le MTM est deja un identifiant, `_pack_for_sysid` suffit.

    Volontairement STRICT (egalite, ou l'un prefixe de l'autre) la ou /drivers/suggest
    raccourcit le prefixe pour proposer un pack : la, un humain tranche ; ici l'injection
    est silencieuse. Or DISM n'installe que les .inf dont l'identifiant materiel
    correspond, donc un pack "presque bon" ne fait pas de degats, il installe des
    pilotes INCOMPLETS — un peripherique muet qu'on ne decouvre qu'a la livraison.
    Sans pack, WinPE n'injecte rien et Windows Update complete : dans le doute, on ne
    cible donc rien.
    """
    key = normalize_model(name)
    if len(key) < 6:      # trop court pour discriminer quoi que ce soit
        return None
    packs = [p for p in session.exec(
        select(DriverPack)
        .where(DriverPack.status.in_(statuts), DriverPack.model_key != "")
        .order_by(DriverPack.os_code.desc())   # Windows11 avant Windows10
    ).all() if p.status != "ready" or p.local_path]
    # L'egalite l'emporte toujours sur un prefixe, quel que soit l'ordre des packs.
    return next((p for p in packs if p.model_key == key), None) or next(
        (p for p in packs
         if p.model_key.startswith(key) or key.startswith(p.model_key)), None)


def _resolve_driver_pack(session: Session, machine: Machine) -> Optional[DriverPack]:
    """Le pack de pilotes retenu pour cette machine, ou None (VM / rien trouve).

    Une VM ne recoit RIEN : son materiel est virtuel et standard (SATA + e1000 ont
    ete choisis exactement pour ca, les pilotes sont *inbox*). Aucun pack Dell/HP/
    Lenovo ne peut correspondre a « Standard PC (Q35 + ICH9, 2009) ».
    """
    if machine.proxmox_vm_id:
        return None
    return (
        session.get(DriverPack, machine.driver_pack_id)
        if machine.driver_pack_id
        # Aucun pack choisi a la main : plutot que de deverser les ~36 GB du
        # dossier entier, on tente d'abord l'identifiant materiel remonte par
        # WinPE, puis son nom commercial — c'est ce que vaut `hw_sysid` chez
        # Dell et HP. `hw_model` en dernier : il n'est renseigne qu'au firstboot,
        # donc absent du tout premier deploiement.
        else (_pack_for_sysid(session, machine.hw_sysid)
              or _pack_for_model_name(session, machine.hw_sysid)
              or _pack_for_model_name(session, machine.hw_model))
    )


def _resolve_driver_dir(machine: Machine) -> str:
    """Chemin du dossier de drivers a injecter, relatif au partage SMB (Z:), en
    notation Windows (backslashes). '' = ne rien injecter (VM, ou aucun pack pret
    pour ce modele) ; 'drivers\\<vendor>\\<key>' = pack cible.

    Il n'y a plus de repli « tout le dossier » : DISM y passait des HEURES (40 Go,
    2 276 .inf en octobre 2026 — 26 h estimees au banc le 08/10), WinPE semblait
    fige, et le poste recevait surtout les pilotes d'autres modeles. Sans pack,
    Windows demarre sur ses pilotes integres et Windows Update complete — comme
    pour un pack « reseau seul ».

    Sans court-circuit VM, on retombe sur le fallback et DISM injecte les ~36 GB du
    dossier entier — 2046 fichiers .inf a travers SMB, des heures de travail pour du
    materiel qui n'existera jamais. Constate sur SRV-WIN-ISO le 2026-08-05.
    """
    if machine.proxmox_vm_id:
        return ""
    with Session(engine) as session:
        pack = _resolve_driver_pack(session, machine)
    if not pack or pack.status != "ready" or not pack.local_path:
        return ""
    share = WIN_SHARE_PATH.rstrip("/")
    if not pack.local_path.startswith(share):
        return ""
    rel = pack.local_path[len(share):].lstrip("/")
    return rel.replace("/", "\\")


def _pack_au_catalogue(session: Session, machine: Machine) -> Optional[DriverPack]:
    """Pour un poste SANS pack pret : celui qui lui irait, s'il existe au catalogue
    sans etre telecharge (cas courant : quelques packs telecharges sur pres de
    deux mille connus). Memes regles strictes que `_resolve_driver_pack`."""
    if machine.proxmox_vm_id:
        return None
    if machine.driver_pack_id:
        return session.get(DriverPack, machine.driver_pack_id)
    statuts = ("available", "error", "downloading")
    return (_pack_for_sysid(session, machine.hw_sysid, statuts)
            or _pack_for_model_name(session, machine.hw_sysid, statuts)
            or _pack_for_model_name(session, machine.hw_model, statuts))


# Packs dont le telechargement a deja ete demande par un deploiement : WinPE peut
# redemander son script avant que le worker n'ait passe le pack en `downloading`.
_packs_demandes: set = set()


def _telecharger_pour_la_suite(pack: DriverPack) -> bool:
    """Lance en tache de fond le telechargement d'un pack qu'un deploiement vient de
    reclamer : ce poste-ci part sans, le prochain de ce modele l'aura. Vrai si le
    telechargement est lance ou deja en cours. Ne leve jamais : un deploiement ne
    doit pas echouer pour ca."""
    if pack.status == "downloading" or pack.id in _packs_demandes:
        return True
    if pack.status not in ("available", "error") or arq_pool is None:
        return False
    try:
        # Route synchrone (thread de FastAPI) : la file arq vit dans la boucle principale.
        anyio.from_thread.run(arq_pool.enqueue_job, "download_driver_pack", pack.id)
    except Exception as e:      # noqa: BLE001
        _hv_log.warning("Telechargement du pack %s non lance : %s", pack.id, e)
        return False
    _packs_demandes.add(pack.id)
    return True


# GUID de la classe « Net » (cartes reseau, filaires ET Wi-Fi), tel qu'il apparait
# dans la section [Version] d'un .inf : ClassGuid={4d36e972-...}.
_NET_CLASS_GUID = "{4d36e972-e325-11ce-bfc1-08002be10318}"
_CLASS_NET_RE = re.compile(r'(?im)^\s*Class\s*=\s*Net\b')


def _inf_text(path: str) -> str:
    """Lit un .inf en tolerant l'UTF-16 (BOM) comme l'ANSI/latin-1 : les deux
    encodages se croisent dans un meme pack constructeur."""
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except Exception:
            pass
    return raw.decode("latin-1", errors="ignore")


def _network_driver_infs(pack: DriverPack) -> list[str]:
    """Chemins (relatifs au partage Z:, en backslashs) des pilotes RESEAU d'un pack.

    « Reseau » = Class=Net (Ethernet ET Wi-Fi), et SANS co-installeur. Le
    co-installeur est justement ce qui fige la passe PnP de sysprep quand il est
    incompatible avec le build Windows (cf. `DriverPack.network_only`) : on l'ecarte
    donc, meme sur un pilote reseau. Il reste assez de pilotes reseau « nus » pour
    que le firstboot atteigne OSIRIS ; le reste des pilotes vient ensuite en ligne.
    """
    root = pack.local_path
    if not root or not os.path.isdir(root):
        return []
    share = WIN_SHARE_PATH.rstrip("/")
    infs: list[str] = []
    for dirpath, _, files in os.walk(root):
        for name in files:
            if not name.lower().endswith(".inf"):
                continue
            full = os.path.join(dirpath, name)
            try:
                txt = _inf_text(full)
            except OSError:
                continue
            low = txt.lower()
            if not (_CLASS_NET_RE.search(txt) or _NET_CLASS_GUID in low):
                continue
            if "coinstallers32" in low:      # co-installeur = risque sysprep
                continue
            if not full.startswith(share):
                continue
            rel = full[len(share):].lstrip("/").replace("/", "\\")
            infs.append(rel)
    return sorted(infs)


@app.get("/winpe-script/{mac}")
def get_winpe_script(mac: str):
    """Script CMD retourné à WinPE pour déployer Windows sur la machine."""
    return _build_winpe_script(validate_mac(mac))


def _build_capture_script(mac: str) -> Response:
    """Script de capture automatique retourné à WinPE quand la machine est en mode capture."""
    job = _capture_jobs.get(mac, {})
    wim_name = job.get("wim_name", "golden.wim")
    _capture_jobs[mac]["status"] = "capturing"
    _capture_sauver(mac)
    content = jinja_env.get_template("winpe-capture.cmd.j2").render(
        mac=mac,
        wim_name=wim_name,
        osiris_ip=OSIRIS_IP,
    )
    return Response(content=content, media_type="text/plain")


# ── Navigateur WIM ────────────────────────────────────────────────────────────

@app.get("/wims", dependencies=[Depends(get_current_user)])
def list_wims():
    """Liste les fichiers .wim disponibles sur le partage Windows."""
    import glob
    wim_dir = WIN_SHARE_PATH
    results = []
    for path in sorted(glob.glob(f"{wim_dir}/*.wim")):
        name = os.path.basename(path)
        if name == "boot.wim":
            continue  # fichier système WinPE, pas une image déployable
        try:
            stat = os.stat(path)
            results.append({
                "name": name,
                "size_mb": round(stat.st_size / 1_048_576),
                "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                "is_golden": name != "install.wim",
            })
        except OSError:
            pass
    return results


# ── Import CSV machines ────────────────────────────────────────────────────────

@app.get("/machines/export", dependencies=[Depends(get_current_user)])
def export_machines():
    """Exporte toutes les machines en CSV (UTF-8-BOM pour compatibilite Excel)."""
    import csv, io
    with Session(engine) as session:
        machines = session.exec(select(Machine)).all()
        profiles = {p.id: p.name for p in session.exec(select(Profile)).all()}
        orgs     = {o.id: o.name for o in session.exec(select(Organization)).all()}
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["mac", "hostname", "client", "os", "status", "organisation", "profil", "modele", "ram_go", "numero_serie", "notes", "deploye_le"])
    for m in machines:
        deployed = m.deployed_at.strftime("%d/%m/%Y %H:%M") if m.deployed_at else ""
        writer.writerow([
            m.mac, m.hostname, m.client, m.os, m.status,
            orgs.get(m.organization_id, ""), profiles.get(m.profile_id, ""),
            m.hw_model, m.hw_ram_gb or "", m.hw_serial, m.notes, deployed,
        ])
    bom = "﻿"
    return Response(content=bom + out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=osiris-machines.csv"})


@app.post("/machines/import", dependencies=[Depends(require_admin)])
async def import_machines(request: Request, current_user: User = Depends(require_admin)):
    """Importe des machines depuis un CSV (mac,hostname,client,os,profile_name).
    Ligne d'en-tête obligatoire. Les machines existantes sont ignorées."""
    import csv, io
    body = await request.body()
    text = body.decode("utf-8-sig").strip()  # utf-8-sig gère le BOM Excel
    reader = csv.DictReader(io.StringIO(text))
    created, skipped, errors = 0, 0, []
    with Session(engine) as session:
        profiles = {p.name.lower(): p for p in session.exec(select(Profile)).all()}
        for i, row in enumerate(reader, start=2):
            try:
                raw_mac  = (row.get("mac") or "").strip()
                hostname = (row.get("hostname") or "").strip()
                client   = (row.get("client") or "").strip()
                os_name  = (row.get("os") or "ubuntu").strip().lower()
                profile_name = (row.get("profile_name") or "").strip()
                if not raw_mac or not hostname or not client:
                    errors.append(f"Ligne {i} : champs obligatoires manquants")
                    continue
                clean_mac = validate_mac(raw_mac)
                if session.exec(select(Machine).where(Machine.mac == clean_mac)).first():
                    skipped += 1
                    continue
                if os_name not in ("ubuntu", "windows", "debian"):
                    os_name = "ubuntu"
                try:
                    hostname = valider_hostname(hostname, os_name)
                    client = valider_texte_libre(client, "Client")
                except HTTPException as e:
                    errors.append(f"Ligne {i} : {e.detail}")
                    continue
                profile = profiles.get(profile_name.lower()) if profile_name else None
                machine = Machine(
                    mac=clean_mac, hostname=hostname, client=client, os=os_name,
                    profile_id=profile.id if profile else None,
                )
                # Une machine importée n'a pas d'organisation : un profil avec
                # WithSecure n'a aucune licence légitime à lui donner.
                _exiger_licences(session, os_name, _resolve_profile(session, machine), None)
                session.add(machine)
                created += 1
            except HTTPException as e:
                errors.append(f"Ligne {i} : {e.detail}")
        session.commit()
    return {"created": created, "skipped": skipped, "errors": errors}


# ── Capture d'image golden ─────────────────────────────────────────────────────

@app.post("/capture/register", dependencies=[Depends(require_admin)])
async def register_capture(mac: str, wim_name: str):
    """Enregistre une MAC en mode capture. Au prochain boot WinPE elle recevra le script de capture.

    Une VM Windows d'OSIRIS ne démarre pas en PXE : c'est OSIRIS qui la renvoie
    sur son CD WinPE (cf. `_vm_vers_capture`). La réponse porte alors une
    consigne pour l'opérateur, qui dépend de l'état de la VM.
    """
    clean_mac = validate_mac(mac)
    wim_name = _nom_de_capture(wim_name)
    if _nom_de_capture_pris(wim_name, clean_mac):
        raise HTTPException(status_code=409, detail=(
            f"« {wim_name} » existe déjà : la capture l'écraserait, et les profils qui "
            f"l'utilisent déploieraient la nouvelle image sans que personne l'ait "
            f"validée. Choisir un autre nom, par exemple « {_nom_de_capture_libre(wim_name, clean_mac)} »."))
    # Le job AVANT de toucher à la VM : une VM qui démarrerait sur WinPE sans
    # job recevrait le script de DÉPLOIEMENT, et effacerait la machine de référence.
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        # Réenregistrer après un échec : la machine est déjà « en attente », c'est
        # le statut d'avant la PREMIÈRE tentative qu'il faudra rendre.
        statut_avant = (_capture_jobs.get(clean_mac, {}).get("statut_avant")
                        or (machine.status if machine else ""))
    _capture_jobs[clean_mac] = {
        "mac": clean_mac,
        "wim_name": wim_name,
        "status": "waiting",
        "registered_at": datetime.now(timezone.utc).isoformat(),
        "statut_avant": statut_avant,
    }
    _capture_sauver(clean_mac)
    try:
        consigne = await _vm_vers_capture(clean_mac)
    except HTTPException:
        _capture_jobs.pop(clean_mac, None)
        _capture_sauver(clean_mac)
        raise
    # Passe la machine en pending pour que le boot route la laisse accéder à WinPE
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
        if machine and machine.status == "deployed":
            _open_new_deploy_run(machine)
            session.add(machine)
            session.commit()
    return {"mac": clean_mac, "wim_name": wim_name, "status": "waiting", "consigne": consigne}


def _vm_windows_proxmox(mac: str) -> Optional[str]:
    """Type d'hyperviseur si la machine est une VM Windows connue d'OSIRIS, sinon None."""
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == mac)).first()
        if not machine or not machine.proxmox_vm_id or not machine.hypervisor_id:
            return None
        if (machine.os or "").lower() != "windows":
            return None
        h = session.get(Hypervisor, machine.hypervisor_id)
        return h.type if h else None


async def _vm_vers_capture(mac: str) -> Optional[str]:
    """Met une VM Windows en position de capture : CD WinPE d'abord.

    Sans cela, la VM redémarrait sur son disque, la machine de référence
    sysprepée faisait son OOBE, et la capture n'avait jamais lieu.

    - VM éteinte (cas normal : `sysprep /shutdown`) → OSIRIS la démarre sur WinPE.
    - VM allumée → l'ordre est seulement ÉCRIT. Pas de cycle d'alimentation comme
      au redéploiement : la VM tourne Windows, peut-être pas encore sysprepé, et
      la couper capturerait une image inutilisable. Proxmox appliquera l'ordre au
      prochain démarrage à froid, celui qui suit `sysprep /shutdown`.

    Contrairement à `_orienter_boot_vm_windows`, ce n'est pas du best-effort :
    l'administrateur est là, et un refus doit lui être montré.
    """
    type_hv = _vm_windows_proxmox(mac)
    if type_hv is None:
        return None
    if type_hv != "proxmox":
        return ("VM vSphere : OSIRIS ne sait pas encore la démarrer sur WinPE. Monter "
                "l'ISO WinPE d'OSIRIS sur son lecteur CD et démarrer dessus.")
    h, vm_id, node = await _vm_verifiee(mac, "démarrage sur WinPE pour capture")
    base = f"/api2/json/nodes/{node}/qemu/{vm_id}"
    config = await _proxmox_get(h, f"{base}/config")
    if "cdrom" not in str(config.get("ide2", "")):
        raise HTTPException(status_code=409, detail=(
            f"La VM {vm_id} n'a plus de lecteur CD (ide2) : elle ne peut pas démarrer "
            f"sur WinPE. Lui remettre l'ISO WinPE d'OSIRIS sur ide2 dans Proxmox, "
            f"puis réenregistrer la capture."))
    await _proxmox_put(h, f"{base}/config", {"boot": "order=ide2;sata0"})
    statut = (await _proxmox_get(h, f"{base}/status/current")).get("status")
    _hv_log.info("VM %s (%s) : ordre de démarrage → CD WinPE pour capture (%s)", vm_id, mac, statut)
    if statut == "stopped":
        await _proxmox_post(h, f"{base}/status/start")
        return "VM démarrée sur WinPE : la capture commence (suivre son journal)."
    return ("La VM est allumée : OSIRIS ne la coupe pas. Lancer sysprep (étape 2) : "
            "elle s'éteindra, puis la démarrer depuis OSIRIS ou Proxmox. Elle "
            "démarrera sur WinPE et la capture commencera.")


async def _vm_apres_capture(mac: str) -> None:
    """Capture réussie : disque d'abord, et VM ÉTEINTE.

    Sans cela, le `wpeutil reboot` final ramenait la VM sur le CD, et WinPE
    recapturait le même disque en boucle. Éteinte plutôt que redémarrée : sur
    son disque, la machine de référence sysprepée ferait son OOBE et ne serait
    plus capturable telle quelle ; la rallumer est un choix de l'administrateur.

    Best-effort, comme `_orienter_boot_vm_windows` : le compte rendu de capture
    ne doit jamais échouer à cause de l'hyperviseur.
    """
    try:
        if _vm_windows_proxmox(mac) != "proxmox":
            return
        h, vm_id, node = await _vm_verifiee(mac, "démarrage sur le disque après capture")
        base = f"/api2/json/nodes/{node}/qemu/{vm_id}"
        await _proxmox_put(h, f"{base}/config", {"boot": "order=sata0"})
        await _proxmox_post(h, f"{base}/status/stop")
        _hv_log.info("VM %s (%s) : capture finie, VM éteinte, démarrage sur le disque", vm_id, mac)
    except Exception as e:
        _hv_log.warning("VM de %s non remise sur son disque après capture : %s", mac, e)


# Images que DISM et WinPE lisent sous ce nom exact : une capture qui les écrase
# casse tous les déploiements suivants (install.wim l'a déjà été plusieurs fois).
NOMS_DE_CAPTURE_INTERDITS = {"install.wim", "boot.wim"}


def _nom_de_capture(wim_name: str) -> str:
    """Nom du .wim capturé : il finit dans un `set` du script WinPE et dans un
    chemin de fichier, donc ni séparateur, ni caractère interprété par cmd."""
    wim_name = wim_name.strip()
    if not wim_name.lower().endswith(".wim"):
        wim_name += ".wim"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.wim", wim_name):
        raise HTTPException(status_code=400, detail=(
            "Nom d'image invalide : lettres, chiffres, point, tiret et souligné "
            "uniquement (ex. Golden_Image.wim)."))
    if wim_name.lower() in NOMS_DE_CAPTURE_INTERDITS:
        raise HTTPException(status_code=400, detail=(
            f"« {wim_name} » est l'image que lisent les déploiements : la capture "
            f"l'écraserait. Choisir un autre nom (ex. Golden_Image.wim)."))
    return wim_name


def _nom_de_capture_pris(wim_name: str, mac: str) -> bool:
    """Déjà une image de ce nom dans le partage, ou promise à une autre capture.

    Sans casse : Windows lit le partage sans distinguer majuscules et minuscules,
    `golden.wim` et `Golden.wim` y désigneraient le même fichier."""
    nom = wim_name.lower()
    try:
        if any(f.lower() == nom for f in os.listdir(WIN_SHARE_PATH)):
            return True
    except OSError:
        pass
    return any(j["wim_name"].lower() == nom for m, j in _capture_jobs.items() if m != mac)


def _nom_de_capture_libre(wim_name: str, mac: str) -> str:
    base = re.sub(r"_v\d+$", "", wim_name[:-4], flags=re.IGNORECASE)
    for n in range(2, 100):
        candidat = f"{base}_v{n}.wim"
        if not _nom_de_capture_pris(candidat, mac):
            return candidat
    return f"{base}_{datetime.now():%Y%m%d}.wim"


def _ranger_capture(wim_name: str) -> None:
    """Déplace l'image capturée du dépôt vers le partage des déploiements.

    Lève RuntimeError si elle n'y est pas : WinPE a annoncé un succès, mais rien
    n'est arrivé, et le dire vaut mieux qu'une image de référence fantôme."""
    source = os.path.join(CAPTURE_SHARE_PATH, wim_name)
    if not os.path.isfile(source):
        raise RuntimeError(f"{wim_name} introuvable dans le dépôt des captures")
    # Le nom était libre à l'enregistrement ; on ne remplace pas pour autant une
    # image arrivée entre-temps. L'image capturée reste dans le dépôt.
    if any(f.lower() == wim_name.lower() for f in os.listdir(WIN_SHARE_PATH)):
        raise RuntimeError(f"une image {wim_name} est apparue dans le partage pendant la "
                           f"capture : rien n'a été remplacé, la capture reste dans le dépôt")
    os.replace(source, os.path.join(WIN_SHARE_PATH, wim_name))


@app.get("/capture", dependencies=[Depends(require_admin)])
def list_captures():
    """Liste les jobs de capture en cours."""
    return {"jobs": list(_capture_jobs.values())}


@app.post("/capture/{mac}/done")
async def capture_done(mac: str, background_tasks: BackgroundTasks, success: bool = True,
                       jeton: Optional[str] = Header(None, alias=jetons.ENTETE)):
    """Appelé par le script WinPE à la fin de la capture."""
    clean_mac = validate_mac(mac)
    _controler_jeton_mac(clean_mac, jeton, "capture-done")
    job = _capture_jobs.get(clean_mac)
    erreur = ""
    if job:
        # Rangée seulement pour une capture réellement lancée (script servi) : la
        # route est appelée sans identifiant, elle ne doit pas permettre de pousser
        # vers le partage un fichier déposé par n'importe qui dans le dépôt.
        if success and job["status"] == "capturing":
            try:
                await run_in_threadpool(_ranger_capture, job["wim_name"])
            except (RuntimeError, OSError) as e:
                success, erreur = False, str(e)
        job["status"] = "done" if success else "failed"
        job["finished_at"] = datetime.now(timezone.utc).isoformat()
        if erreur:
            job["error"] = erreur
        _capture_sauver(clean_mac)
        # Échec : la VM reste sur WinPE, dont l'écran dit quoi faire (capture
        # manuelle possible, cf. /capture/{mac}/ranger).
        if success:
            _capture_rendre_statut(clean_mac)
            background_tasks.add_task(_vm_apres_capture, clean_mac)
    await manager.broadcast({"type": "capture_done", "mac": clean_mac, "success": success})
    return {"ok": True}


@app.post("/capture/{mac}/ranger", dependencies=[Depends(require_admin)])
def ranger_capture(mac: str):
    """Range à la main une image capturée hors du script (capture manuelle depuis
    WinPE après un échec) : elle a atterri dans le dépôt, pas dans le partage."""
    clean_mac = validate_mac(mac)
    job = _capture_jobs.get(clean_mac)
    if not job:
        raise HTTPException(status_code=404, detail="Aucune capture enregistrée pour cette machine")
    try:
        _ranger_capture(job["wim_name"])
    except RuntimeError as e:
        raise HTTPException(status_code=404, detail=(
            f"{e} : la capture manuelle doit écrire Z:\\{job['wim_name']}, "
            f"avec Z: le dépôt \\\\{OSIRIS_IP}\\captures."))
    job["status"] = "done"
    job.pop("error", None)
    job["finished_at"] = datetime.now(timezone.utc).isoformat()
    _capture_sauver(clean_mac)
    _capture_rendre_statut(clean_mac)
    return job


@app.delete("/capture/{mac}", dependencies=[Depends(require_admin)])
async def delete_capture(mac: str):
    """Supprime un job de capture (terminé ou annulé).

    Sans job, WinPE sert le script de déploiement : la machine doit d'abord avoir
    retrouvé son statut, le garde-fou anti-réinstallation la protège alors."""
    clean_mac = validate_mac(mac)
    _capture_rendre_statut(clean_mac)
    if _vm_windows_proxmox(clean_mac) == "proxmox":
        try:
            h, vm_id, node = await _vm_verifiee(clean_mac, "démarrage sur le disque")
            await _proxmox_put(h, f"/api2/json/nodes/{node}/qemu/{vm_id}/config", {"boot": "order=sata0"})
        except Exception as e:
            _hv_log.warning("VM de %s non remise sur son disque : %s", clean_mac, e)
    _capture_jobs.pop(clean_mac, None)
    _capture_sauver(clean_mac)
    return {"ok": True}


# ── Drivers constructeurs ──────────────────────────────────────────────────────

def _sans_doublons_win10(packs: list[DriverPack]) -> list[DriverPack]:
    """Retire les packs Windows 10 encore au catalogue quand le même modèle a un
    pack Windows 11 : on ne déploie que du Windows 11, le doublon ne fait que
    rallonger la liste et tendre un piège.

    On garde en revanche :
    - le Win10 d'un modèle SANS pack Win11 : c'est le repli des vieux modèles,
      leurs pilotes Win10 passent souvent sous Win11 ;
    - un Win10 téléchargé, en cours ou en erreur : il est sur le disque ou
      demande une action, le cacher le rendrait invisible.
    """
    avec_w11 = {(p.vendor, p.model_key) for p in packs if p.os_code == "Windows11"}
    return [p for p in packs
            if not (p.os_code == "Windows10" and p.status == "available"
                    and (p.vendor, p.model_key) in avec_w11)]


@app.get("/drivers", dependencies=[Depends(get_current_user)])
def list_driver_packs(vendor: Optional[str] = None, os_code: Optional[str] = None):
    """Liste les packs de drivers connus (après sync catalogue)."""
    with Session(engine) as session:
        query = select(DriverPack)
        if vendor:
            query = query.where(DriverPack.vendor == vendor.lower())
        if os_code:
            query = query.where(DriverPack.os_code == os_code)
        packs = session.exec(query.order_by(DriverPack.vendor, DriverPack.model)).all()
        if os_code != "Windows10":
            packs = _sans_doublons_win10(packs)
        return [
            {
                "id": p.id, "vendor": p.vendor, "model": p.model,
                "os_code": p.os_code, "size_mb": p.size_mb,
                "status": p.status, "local_path": p.local_path,
                "error": p.error, "hw_ids": p.hw_ids,
                "download_url": p.download_url,
                "network_only": p.network_only,
                "catalog_updated": p.catalog_updated.isoformat(),
            }
            for p in packs
        ]


class PackReglage(SQLModel):
    network_only: bool


@app.patch("/drivers/{pack_id}")
def regler_pack(pack_id: int, body: PackReglage, current_user: User = Depends(require_admin)):
    """« Réseau seul » : n'injecter hors-ligne que les pilotes réseau du pack.

    Pour un modèle dont le pack complet fige sysprep (cf. DriverPack.network_only).
    Jusqu'au 03/12, ça ne se réglait qu'en base. Pris en compte au prochain
    déploiement : le script WinPE est rendu à la demande."""
    with Session(engine) as session:
        pack = session.get(DriverPack, pack_id)
        if not pack:
            raise HTTPException(404, "Pack introuvable")
        if pack.network_only != body.network_only:
            _log(session, current_user, "driver_pack_network_only", details={
                "pack": pack.id, "modele": pack.model, "os": pack.os_code,
                "avant": pack.network_only, "apres": body.network_only})
            pack.network_only = body.network_only
            session.add(pack)
            session.commit()
        return {"id": pack_id, "network_only": body.network_only}


@app.post("/drivers/sync/dell", status_code=202)
async def sync_dell(current_user: User = Depends(require_admin)):
    await arq_pool.enqueue_job("sync_dell_catalog")
    return {"detail": "Synchronisation catalogue Dell lancée"}


@app.post("/drivers/sync/hp", status_code=202)
async def sync_hp(current_user: User = Depends(require_admin)):
    await arq_pool.enqueue_job("sync_hp_catalog")
    return {"detail": "Synchronisation catalogue HP lancée"}


@app.post("/drivers/sync/lenovo", status_code=202)
async def sync_lenovo(current_user: User = Depends(require_admin)):
    await arq_pool.enqueue_job("sync_lenovo_catalog")
    return {"detail": "Synchronisation catalogue Lenovo lancée"}


@app.post("/drivers/{pack_id}/download", status_code=202)
async def download_pack(pack_id: int, current_user: User = Depends(require_admin)):
    """
    Lance le téléchargement d'un pack de drivers spécifique en tâche de fond.
    Durée : 5-30 min selon la taille (300 MB à 3 GB) et la bande passante.
    Le pack est extrait dans /srv/data/windows/drivers/<vendor>/<model_key>-<os_code>/
    et sera automatiquement injecté par WinPE lors du prochain déploiement.
    """
    with Session(engine) as session:
        pack = session.get(DriverPack, pack_id)
        if not pack:
            raise HTTPException(404, "Pack introuvable")
        if pack.status == "downloading":
            raise HTTPException(409, "Ce pack est déjà en cours de téléchargement")
    await arq_pool.enqueue_job("download_driver_pack", pack_id)
    return {"detail": f"Téléchargement lancé pour le pack #{pack_id}"}


@app.get("/drivers/suggest")
def suggest_driver(vendor: str, model: str, sysid: str = ""):
    """
    Retourne le meilleur pack de drivers pour un couple vendeur+modèle.
    Appelé par osiris-firstboot.ps1 avec les infos matériel détectées par Windows.
    Préfère Windows 11 à Windows 10, et les packs déjà téléchargés (ready).

    `sysid` (identifiant matériel constructeur) prime sur le nom quand il est
    fourni : c'est le seul critère qui distingue un ThinkPad T15 d'un T15g.
    """
    key = normalize_model(model)
    with Session(engine) as session:
        exact = _pack_for_sysid(session, sysid)
        if exact:
            return {
                "id": exact.id, "vendor": exact.vendor, "model": exact.model,
                "os_code": exact.os_code, "size_mb": exact.size_mb,
                "status": exact.status, "download_url": exact.download_url,
                "local_path": exact.local_path, "matched_on": "hw_id",
            }
        # Stratégie de recherche bidirectionnelle :
        # 1. catalog_key.startswith(query)  → "optiplex7090tower" pour query "optiplex7090"
        # 2. query.startswith(catalog_key)  → "optiplex7090" pour query "optiplex7090tower"
        # On essaie du plus précis au plus large (on raccourcit le préfixe si pas de résultat).
        results = []
        # On ne dégrade le préfixe que de 4 caractères max pour éviter les faux positifs.
        # ex: "optiplex7090" → essaie jusqu'à "optiplex70" (4 de moins) mais pas "opti".
        min_prefix = max(6, len(key) - 4)
        for prefix_len in range(len(key), min_prefix - 1, -1):
            prefix = key[:prefix_len]
            results = session.exec(
                select(DriverPack)
                .where(
                    DriverPack.vendor == vendor.lower(),
                    DriverPack.model_key.startswith(prefix),
                )
                .order_by(
                    DriverPack.os_code.desc(),   # Windows11 avant Windows10
                    DriverPack.status.desc(),     # "ready" avant "available"
                )
            ).all()
            if results:
                break

        if not results:
            raise HTTPException(404, f"Aucun driver pack pour {vendor} {model!r}")

        p = results[0]
        return {
            "id": p.id, "vendor": p.vendor, "model": p.model,
            "os_code": p.os_code, "size_mb": p.size_mb,
            "status": p.status, "download_url": p.download_url,
            "local_path": p.local_path, "matched_on": "model_name",
        }



_honeypot_log = logging.getLogger("osiris.honeypot")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")


class BatchStatusBody(SQLModel):
    macs: list[str]
    status: str = "pending"


@app.post("/machines/batch-status")
async def batch_status(body: BatchStatusBody, background_tasks: BackgroundTasks,
                       current_user: User = Depends(get_current_user)):
    """Passe une liste de machines au statut donné (ex: pending pour un redéploiement en lot)."""
    if body.status not in ("pending", "deploying", "deployed", "failed"):
        raise HTTPException(status_code=400, detail="Statut invalide")
    updated = []
    with Session(engine) as session:
        for raw_mac in body.macs:
            try:
                clean_mac = validate_mac(raw_mac)
            except HTTPException:
                continue
            machine = session.exec(select(Machine).where(Machine.mac == clean_mac)).first()
            if machine:
                if body.status == "pending":
                    _open_new_deploy_run(machine)
                else:
                    machine.status = body.status
                _record_deploy_event(session, machine, body.status)
                session.add(machine)
                updated.append(clean_mac)
        if updated:
            _log(session, current_user, "batch_status", details={"macs": updated, "status": body.status})
        session.commit()
    for mac in updated:
        await manager.broadcast({"type": "status", "mac": mac, "status": body.status})
        # Comme le redéploiement unitaire : sans ça, une VM Windows redémarrait sur
        # le Windows déjà installé et restait « en attente » pour toujours.
        if body.status == "pending":
            background_tasks.add_task(_orienter_boot_vm_windows, mac, True)
    return {"updated": updated}




_HONEYPOT_ART = """\
::  ====================================================================
::                    STOP ! ATTENTION HACKERMAN !
::  ====================================================================
::
::       .---.
::      /     \\       Tu es fier de toi ? Tu as sniffé le réseau
::      \\.---./       et fouillé dans nos partages SMB ?
::       |o_o|
::       |:_/|        Sache que ce compte 'osiris_technicien' :
::      //   \\\\       1. Est restreint en LECTURE SEULE.
::     (|     |)      2. N'a accès qu'à des fichiers ISO publics.
::    /'\\\\_ _/`\\\\     3. Ne te permettra JAMAIS de pivoter sur l'infra.
::    \\___)=(___)
::
::  Bref, tu as perdu ton temps. Bisous de l'équipe OSIRIS. 😎
::  ====================================================================
"""


@app.get("/admin-backup")
@app.post("/admin-backup")
@app.get("/admin-credentials")
@app.post("/admin-credentials")
@app.get("/.env")
@app.get("/config/database")
@limiter.limit("5/minute")
async def honeypot(request: Request):
    ip = (
        request.headers.get("X-Real-IP")
        or request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        or request.client.host
    )
    _honeypot_log.warning(
        "HONEYPOT HIT — method=%s path=%s ip=%s ua=%s",
        request.method, request.url.path, ip,
        request.headers.get("User-Agent", "—"),
    )
    body = (
        _HONEYPOT_ART
        + f":: IP enregistrée : {ip}\n"
        + ":: Cadeau de consolation : https://www.youtube.com/watch?v=dQw4w9WgXcQ\n"
    )
    return Response(content=body, media_type="text/plain; charset=utf-8", status_code=418)


# ── Hyperviseurs (Proxmox) ────────────────────────────────────────────────────

class HypervisorCreate(SQLModel):
    name: str
    type: str = "proxmox"
    url: str
    token_id: str = ""
    token_secret: str = ""
    # Verification TLS activee par defaut : le jeton peut detruire des VM, il n'a
    # rien a faire sur une session interceptable (cf. `Hypervisor.tls_verify`).
    tls_verify: bool = True
    ca_cert: str = ""
    pool: str = ""
    snippets_storage: str = ""
    callback_url: str = ""
    zabbix_server: str = ""
    ssh_root_keys: str = ""
    ssh_password_login: bool = False
    organization_id: Optional[int] = None

class HypervisorPatch(SQLModel):
    name: Optional[str] = None
    url: Optional[str] = None
    token_id: Optional[str] = None
    token_secret: Optional[str] = None
    type: Optional[str] = None
    tls_verify: Optional[bool] = None
    ca_cert: Optional[str] = None
    pool: Optional[str] = None
    snippets_storage: Optional[str] = None
    callback_url: Optional[str] = None
    zabbix_server: Optional[str] = None
    ssh_root_keys: Optional[str] = None
    ssh_password_login: Optional[bool] = None
    organization_id: Optional[int] = None


def _hypervisor_dict(h: Hypervisor) -> dict:
    return {
        "id": h.id,
        "name": h.name,
        "type": h.type,
        "url": h.url,
        "token_id": h.token_id,
        "token_secret": "***" if h.token_secret else "",
        "tls_verify": h.tls_verify,
        # Le PEM lui-meme n'est pas renvoye : il ne sert a rien a l'affichage, et
        # trente lignes de base64 ne disent pas si l'on a colle le bon fichier.
        # `ca_resume` donne l'autorite et sa date d'expiration, qui le disent.
        "ca_present": bool((h.ca_cert or "").strip()),
        "ca_resume": _resume_autorite(h.ca_cert),
        "pool": h.pool or "",
        "snippets_storage": h.snippets_storage or "",
        "callback_url": h.callback_url or "",
        "zabbix_server": h.zabbix_server or "",
        "ssh_root_keys": h.ssh_root_keys or "",
        "ssh_password_login": bool(h.ssh_password_login),
        "organization_id": h.organization_id,
        "created_at": h.created_at.isoformat(),
    }


_tls_avertis: dict[int, datetime] = {}
_TLS_RAPPEL = timedelta(hours=1)


def _avertir_tls_non_verifie(h: Hypervisor) -> None:
    """Signale un hyperviseur joint sans vérifier son certificat, une fois par heure.

    Cadencé : `vm-status` est interrogé en boucle par l'interface, et un
    avertissement par appel noierait le journal — donc l'inverse du but.
    """
    maintenant = datetime.now(timezone.utc)
    dernier = _tls_avertis.get(h.id or 0)
    if dernier and maintenant - dernier < _TLS_RAPPEL:
        return
    _tls_avertis[h.id or 0] = maintenant
    _hv_log.warning(
        "Hyperviseur « %s » (%s) joint SANS vérification du certificat TLS : le "
        "jeton d'API, qui peut détruire des VM, circule sur une session "
        "interceptable. Installer un certificat de confiance puis cocher "
        "« Vérifier le certificat TLS » sur la fiche.",
        h.name, h.url,
    )


def _contexte_ssl(h: Hypervisor):
    """
    Comment vérifier l'identité de l'hyperviseur. Trois états, un seul interrupteur.

    `tls_verify` reste le maître d'œuvre — c'est ce qui garde un retour arrière à
    un clic — et `ca_cert` dit seulement CONTRE QUOI vérifier :

    - `tls_verify` faux                → aucune vérification (et un avertissement)
    - `tls_verify` vrai, `ca_cert` vide → le magasin système, comme un navigateur
    - `tls_verify` vrai, `ca_cert` posé → CETTE autorité, et elle seule

    Le troisième cas est celui qui compte : un cluster Proxmox signe ses nœuds avec
    sa propre autorité, qu'aucun magasin public ne connaît. La lui donner suffit,
    et la restreindre à cet hyperviseur-là vaut mieux que de l'installer sur tout
    le système — OSIRIS n'a aucune raison de faire confiance à cette autorité pour
    joindre autre chose.

    Renvoie ce qu'attend `aiohttp` : `False` pour ne rien vérifier, un contexte
    sinon.
    """
    if not h.tls_verify:
        _avertir_tls_non_verifie(h)
        return False
    pem = (getattr(h, "ca_cert", "") or "").strip()
    if not pem:
        return ssl.create_default_context()
    try:
        return ssl.create_default_context(cadata=pem)
    except ssl.SSLError as e:
        # Un PEM invalide déclencherait sinon la même erreur à chaque appel, avec
        # un message de bibliothèque que personne ne relie au champ mal collé.
        raise HTTPException(status_code=502, detail=(
            f"Le certificat d'autorité de « {h.name} » est illisible ({e}). Recoller "
            f"le contenu de /etc/pve/pve-root-ca.pem, en-têtes BEGIN/END compris."))


def _diagnostic_tls(h: Hypervisor, exc: Exception) -> str:
    """
    Message d'échec de connexion, en nommant la cause quand c'est le TLS.

    Les deux causes possibles ont des correctifs OPPOSÉS, et la bibliothèque les
    présente sous la même exception : autant les séparer ici plutôt que de laisser
    l'opérateur chercher.
    """
    brut = str(exc)
    if "CERTIFICATE_VERIFY_FAILED" in brut or "certificate verify failed" in brut:
        if "Hostname mismatch" in brut or "IP address mismatch" in brut:
            return (f"Certificat refusé par « {h.name} » : il est valide, mais ne couvre "
                    f"PAS l'adresse utilisée dans l'URL de la fiche. Un certificat vaut "
                    f"pour les noms et IP qu'il déclare — soit mettre dans l'URL un nom "
                    f"qu'il couvre (et qu'OSIRIS sache résoudre), soit régénérer le "
                    f"certificat du nœud pour y inclure cette adresse. Détail : {brut[:180]}")
        return (f"Certificat de « {h.name} » non validé : l'autorité fournie ne l'a pas "
                f"signé, ou aucune autorité n'est renseignée. Un cluster Proxmox utilise "
                f"sa propre autorité — coller /etc/pve/pve-root-ca.pem dans le champ "
                f"prévu. Détail : {brut[:180]}")
    return f"Impossible de joindre Proxmox : {exc}"


def _resume_autorite(pem: str) -> dict:
    """
    De quoi relire un certificat d'autorité collé, sans l'afficher en entier.

    Une zone de texte de trente lignes ne dit pas à l'opérateur s'il a collé le
    bon fichier ; « PVE Cluster Manager CA, expire en 2034 », si.
    """
    pem = (pem or "").strip()
    if not pem:
        return {}
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        c = x509.load_pem_x509_certificate(pem.encode())

        # L'ORGANISATION d'abord, le nom commun en repli. Un cluster Proxmox se
        # présente avec « CN = Proxmox Virtual Environment » et
        # « O = PVE Cluster Manager CA » : le premier est générique et identique
        # sur tous les clusters du monde, le second dit ce que le badge doit
        # répondre — « à qui est cette autorité ». Prendre le premier champ venu
        # affichait donc le moins informatif des deux.
        def champ(oid):
            v = c.subject.get_attributes_for_oid(oid)
            return str(v[0].value) if v else ""

        nom = champ(NameOID.ORGANIZATION_NAME) or champ(NameOID.COMMON_NAME) or "?"
        return {"autorite": nom, "expire_le": c.not_valid_after_utc.date().isoformat()}
    except Exception as e:
        return {"erreur": f"certificat illisible ({str(e)[:90]})"}


def _valider_autorite(pem: Optional[str]) -> str:
    """
    Refuse un certificat d'autorité illisible AU MOMENT DE L'ENREGISTRER.

    Sans ce contrôle, un copier-coller tronqué s'enregistre sans broncher et ne se
    manifeste qu'au prochain appel à l'hyperviseur — sous la forme d'une erreur de
    bibliothèque, dans un contexte qui ne rappelle plus qu'on vient de coller un
    certificat. Autant refuser tout de suite, en désignant le champ fautif.

    Vide est valide : c'est le retour au magasin système.
    """
    pem = (pem or "").strip()
    if not pem:
        return ""
    try:
        from cryptography import x509
        x509.load_pem_x509_certificate(pem.encode())
    except Exception as e:
        raise HTTPException(status_code=400, detail=(
            f"Certificat d'autorité illisible ({str(e)[:120]}). Attendu : le contenu "
            f"de /etc/pve/pve-root-ca.pem, avec ses lignes « -----BEGIN CERTIFICATE----- » "
            f"et « -----END CERTIFICATE----- »."))
    return pem


async def _proxmox_request(h: Hypervisor, method: str, path: str, data: dict | None = None) -> dict:
    """Appel HTTP sur l'API Proxmox. Lève HTTPException si échec."""
    import aiohttp
    secret = decrypt(h.token_secret or "")
    if not secret:
        raise HTTPException(status_code=502, detail="Token Proxmox non déchiffrable - vérifier FERNET_KEY ou reconfigurer le secret")
    headers = {"Authorization": f"PVEAPIToken={h.token_id}={secret}"}
    url = h.url.rstrip("/") + path
    connector = aiohttp.TCPConnector(ssl=_contexte_ssl(h))
    try:
        async with aiohttp.ClientSession(connector=connector) as session:
            req = getattr(session, method.lower())
            kwargs: dict = {"headers": headers, "timeout": aiohttp.ClientTimeout(total=30)}
            if data is not None:
                kwargs["json"] = data
            async with req(url, **kwargs) as resp:
                if resp.status not in (200, 201):
                    text = await resp.text()
                    raise HTTPException(status_code=502, detail=f"Proxmox {resp.status}: {text[:300]}")
                body = await resp.json()
                return body.get("data", body)
    except aiohttp.ClientError as e:
        raise HTTPException(status_code=502, detail=_diagnostic_tls(h, e))


async def _proxmox_get(h: Hypervisor, path: str) -> dict:
    return await _proxmox_request(h, "GET", path)


async def _proxmox_post(h: Hypervisor, path: str, data: dict | None = None) -> dict:
    return await _proxmox_request(h, "POST", path, data)


async def _proxmox_put(h: Hypervisor, path: str, data: dict) -> dict:
    return await _proxmox_request(h, "PUT", path, data)


async def _proxmox_delete(h: Hypervisor, path: str) -> dict:
    return await _proxmox_request(h, "DELETE", path)


# ── Identité des VM : vérifier le numéro AVANT d'écrire ────────────────────────
#
# Tout ce bloc existe pour une seule raison : `proxmox_vm_id` est un ENTIER
# RECYCLÉ, pas une identité. `cluster/nextid` rend le plus petit identifiant
# libre — donc une VM supprimée à la main sans retirer sa fiche OSIRIS laisse un
# numéro qui repart au tourniquet, et la fiche se met à désigner la VM de
# quelqu'un d'autre. À partir de là, chaque action frappe la mauvaise machine :
# purge, rollback de snapshot, arrêt franc, et surtout retour sur le CD WinPE,
# qui RÉINSTALLE le disque.
#
# La parade est de comparer, avant chaque écriture, une ancre que Proxmox ne
# recycle pas : l'UUID SMBIOS, généré à la création et neuf sur chaque clone.
# En cas de doute on refuse l'action — jamais l'inverse.

_IDENT_CONFORME  = "conforme"    # le numéro désigne bien la VM de la fiche
_IDENT_ABSENTE   = "absente"     # l'hyperviseur ne connaît aucune VM sous ce numéro
_IDENT_ETRANGERE = "etrangere"   # le numéro désigne une AUTRE VM : ne rien toucher


def _uuid_smbios(cfg: dict | None) -> str:
    """UUID SMBIOS d'une config Proxmox (« smbios1: uuid=… »), '' s'il est absent."""
    m = re.search(r"uuid=([0-9a-fA-F-]{36})", str((cfg or {}).get("smbios1", "")))
    return m.group(1).lower() if m else ""


PREFIXE_JETON_SMBIOS = "osiris-jeton:"


def _smbios_avec_jeton(cfg: dict | None, jeton: str) -> str:
    """La ligne `smbios1` d'une VM Proxmox qui porte son jeton en numéro de série.

    Proxmox n'a pas de guestinfo : le numéro de série SMBIOS est le seul canal
    de l'hyperviseur vers la VM que l'invité lit sans réseau
    (/sys/class/dmi/id/product_serial, root seul). Le préfixe empêche l'agent de
    prendre le vrai numéro de série d'une machine pour un jeton.

    L'UUID est CONSERVÉ : c'est l'ancre d'identité de la fiche (`vm_uuid`). Un
    numéro de série hérité du gabarit est écrasé — vide s'il n'y a pas de jeton."""
    uuid_vm = _uuid_smbios(cfg) or str(uuid_lib.uuid4())
    if not jeton:
        return f"uuid={uuid_vm}"
    serie = base64.b64encode((PREFIXE_JETON_SMBIOS + jeton).encode()).decode()
    return f"uuid={uuid_vm},serial={serie},base64=1"


async def _config_vm(h: Hypervisor, node: str, vm_id: int) -> Optional[dict]:
    """Config d'une VM, ou None si l'hyperviseur n'en connaît aucune sous ce numéro."""
    try:
        cfg = await _proxmox_get(h, f"/api2/json/nodes/{node}/qemu/{vm_id}/config")
    except HTTPException:
        return None
    return cfg if isinstance(cfg, dict) else None


async def _etat_identite_vm(h: Optional[Hypervisor], node: str, vm_id: int,
                            vm_uuid: str, hostname: str) -> tuple[str, str]:
    """
    Le numéro `vm_id` désigne-t-il bien la VM décrite par (`vm_uuid`, `hostname`) ?

    Renvoie (état, détail). Sur un état conforme obtenu par le NOM, le détail
    porte l'UUID relu : l'appelant le grave dans la fiche, et la vérification
    suivante se fera sur l'ancre forte.
    """
    if not h or h.type != "proxmox":
        # vSphere agit sur une poignée d'objet obtenue par `_find_vm`, pas sur un
        # numéro réutilisable, et son chemin d'échec ne détruit rien (`vm_id = 0`).
        return _IDENT_CONFORME, ""

    cfg = await _config_vm(h, node, vm_id)
    if cfg is None:
        return _IDENT_ABSENTE, f"aucune VM {vm_id} sur le nœud « {node} »"

    uuid_reel = _uuid_smbios(cfg)
    if vm_uuid:
        if uuid_reel and uuid_reel == vm_uuid.strip().lower():
            return _IDENT_CONFORME, ""
        return _IDENT_ETRANGERE, (
            f"la VM {vm_id} porte l'UUID {uuid_reel or '(aucun)'} alors que la fiche "
            f"attend {vm_uuid} — ce numéro a été réattribué à une autre VM")

    # Fiche sans ancre : créée avant ce garde-fou. Le nom est le seul repère, et
    # OSIRIS nomme toujours ses VM d'après le hostname de la fiche.
    nom = str(cfg.get("name", "")).strip().lower()
    if nom and nom == (hostname or "").strip().lower():
        return _IDENT_CONFORME, uuid_reel
    return _IDENT_ETRANGERE, (
        f"la VM {vm_id} s'appelle « {nom or '(sans nom)'} » alors que la fiche attend "
        f"« {hostname} » — ce numéro ne désigne pas cette machine")


def _log_systeme(session: Session, action: str, target_mac: str | None = None,
                 details: dict | None = None) -> None:
    """Entrée d'audit d'une action déclenchée par OSIRIS lui-même, sans opérateur.

    Les refus du garde-fou d'identité doivent laisser une trace même quand
    personne n'a cliqué : ils se produisent dans les tâches de fond (rapport de
    statut d'une machine, orientation du boot).
    """
    session.add(AuditLog(
        user_id=None, user_email="système", action=action,
        target_mac=target_mac,
        details=json.dumps(details, ensure_ascii=False) if details else None,
    ))


def _graver_uuid_vm(mac: str, uuid_vm: str) -> None:
    """Grave l'ancre d'identité d'une fiche qui n'en avait pas encore (best-effort)."""
    if not uuid_vm:
        return
    try:
        with Session(engine) as session:
            m = session.exec(select(Machine).where(Machine.mac == mac)).first()
            if m and not m.vm_uuid:
                m.vm_uuid = uuid_vm
                session.add(m)
                session.commit()
                _hv_log.info("Fiche %s : UUID de VM %s gravé (identifiée par son nom)",
                             mac, uuid_vm)
    except Exception:
        _hv_log.exception("UUID de la VM de %s non gravé", mac)


async def _vm_verifiee(mac: str, action: str, *,
                       tolerer_absente: bool = False) -> tuple[Hypervisor, int, str]:
    """
    (hyperviseur, vm_id, nœud) d'une machine, APRÈS avoir vérifié que le numéro
    désigne bien sa VM. À utiliser partout où l'on s'apprête à écrire.

    - numéro étranger  → 409, rien n'est touché, et l'audit garde le refus.
    - VM absente       → 404, sauf `tolerer_absente` (suppression de fiche, où une
                         VM déjà disparue n'est pas une erreur).
    """
    h, vm_id, node = _get_vm_and_hypervisor(mac)
    with Session(engine) as session:
        machine = session.exec(select(Machine).where(Machine.mac == mac)).first()
        vm_uuid  = machine.vm_uuid if machine else ""
        hostname = machine.hostname if machine else ""

    etat, detail = await _etat_identite_vm(h, node, vm_id, vm_uuid, hostname)

    if etat == _IDENT_ETRANGERE:
        _hv_log.error("REFUS « %s » sur la VM %s (%s) : %s", action, vm_id, mac, detail)
        with Session(engine) as session:
            _log_systeme(session, "vm_identite_refusee", target_mac=mac, details={
                "action_refusee": action, "vm_id": vm_id, "node": node,
                "hypervisor_id": h.id if h else None, "motif": detail,
            })
            session.commit()
        raise HTTPException(status_code=409, detail=(
            f"Action « {action} » refusée : {detail}. La fiche OSIRIS et "
            f"l'hyperviseur ont divergé — vérifier la VM dans l'interface Proxmox, "
            f"puis corriger ou supprimer la fiche. Aucune modification n'a été faite."))

    if etat == _IDENT_ABSENTE and not tolerer_absente:
        raise HTTPException(status_code=404, detail=(
            f"Action « {action} » impossible : {detail}. La VM a probablement été "
            f"supprimée côté hyperviseur ; la fiche OSIRIS est à retirer."))

    if etat == _IDENT_CONFORME and detail:
        _graver_uuid_vm(mac, detail)     # identifiée par son nom : on pose l'ancre

    return h, vm_id, node


async def _proxmox_upload_snippet(h: Hypervisor, node: str, storage: str, filename: str, content: str) -> None:
    """Upload un fichier texte dans le stockage snippets de Proxmox."""
    import aiohttp
    secret = decrypt(h.token_secret or "")
    headers = {"Authorization": f"PVEAPIToken={h.token_id}={secret}"}
    url = h.url.rstrip("/") + f"/api2/json/nodes/{node}/storage/{storage}/upload"
    connector = aiohttp.TCPConnector(ssl=_contexte_ssl(h))
    form = aiohttp.FormData()
    form.add_field("content", "snippets")
    form.add_field("filename", filename)
    form.add_field("file", content.encode("utf-8"), filename=filename, content_type="text/yaml")
    try:
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.post(url, headers=headers, data=form,
                                    timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status not in (200, 201):
                    text = await resp.text()
                    raise HTTPException(status_code=502, detail=f"Upload snippet Proxmox: {text[:200]}")
    except aiohttp.ClientError as e:
        raise HTTPException(status_code=502, detail=f"Impossible d'uploader le snippet : {e}")


# Nom FIXE de l'ISO WinPE, côté OSIRIS comme côté hyperviseurs. Elle est construite
# à partir de backend/static/winpe/ et DOIT être régénérée en même temps que boot.wim
# (cf. README) : rien ne le fait automatiquement aujourd'hui.
WINPE_ISO_NAME = "osiris-winpe.iso"
# Chemin local, en constante : l'ISO est gitignorée (`**/*.iso`) et absente en CI,
# les tests détournent donc cette variable plutôt que de fabriquer 660 Mo.
WINPE_ISO_PATH = os.path.join(os.path.dirname(__file__), "static", WINPE_ISO_NAME)
# Le boot.wim que l'ISO est censée contenir. Servi tel quel au démarrage iPXE.
WINPE_BOOT_WIM_PATH = os.path.join(os.path.dirname(__file__), "static", "winpe",
                                   "sources", "boot.wim")


def etat_iso_winpe() -> str:
    """« ok », « absente » ou « perimee », selon l'âge de l'ISO face à boot.wim.

    Rien ne régénère l'ISO quand `boot.wim` change : elle se construit à la main
    depuis `backend/static/winpe/`. Une ISO plus ancienne que le `boot.wim`
    qu'elle est censée contenir déploie l'ancien WinPE sur toutes les VM — et le
    déploiement *réussit*, ce qui est le pire des cas : aucune erreur, aucune
    trace, seulement un comportement qui ne correspond plus au code.

    Comparer les dates ne prouve pas que l'ISO contient ce `boot.wim`-là ; ça
    prouve seulement qu'elle ne peut pas le contenir si elle lui est antérieure.
    C'est suffisant pour transformer une panne muette en avertissement.
    """
    if not os.path.exists(WINPE_ISO_PATH):
        return "absente"
    if (os.path.exists(WINPE_BOOT_WIM_PATH)
            and os.path.getmtime(WINPE_BOOT_WIM_PATH) > os.path.getmtime(WINPE_ISO_PATH)):
        return "perimee"
    return "ok"


# Au-dela de ce delai, une fiche encore « pending » n'attend plus : elle est muette.
# Trente minutes couvrent tres largement un clone qui demarre, finit son OOBE et
# rappelle — les deploiements observes rappellent en deux a quatre minutes.
DEPLOIEMENT_MUET_MINUTES = 30


def deploiements_muets(seuil_minutes: int = DEPLOIEMENT_MUET_MINUTES) -> int:
    """Combien de fiches de VM ont ete creees sans jamais rappeler.

    Le mode de panne que cette sonde rend visible est le plus desagreable de
    tous : la creation REUSSIT. L'hyperviseur cree la VM, OSIRIS relit la MAC
    attribuee, la fiche est correcte, l'API rend 201. Puis l'agent grave dans le
    gabarit n'arrive pas a se lire son adresse, la VM part en APIPA, et plus rien
    ne se produit — aucun evenement de deploiement, aucune erreur, aucune trace.
    La fiche reste « pending » indefiniment, indistinguable d'une fiche creee a
    l'instant. Le 25/08, personne n'a rien vu pendant deux semaines.

    On ne compte que les fiches portant un `hypervisor_id` : une machine
    PHYSIQUE peut legitimement attendre des jours qu'on la demarre, alors qu'une
    VM, elle, a ete allumee par OSIRIS au moment meme de sa creation. Attendre
    plus de quelques minutes n'y a aucun sens.

    Renvoie un COMPTEUR, pas la liste des machines : `/health` n'est pas
    authentifie (seul le reseau interne y accede), et une sonde a besoin d'un
    nombre a surveiller, pas d'un inventaire. Les fiches concernees se lisent
    dans l'interface, qui exige une session.
    """
    limite = datetime.now(timezone.utc) - timedelta(minutes=seuil_minutes)
    try:
        with Session(engine) as session:
            return session.exec(
                select(func.count()).select_from(Machine).where(
                    Machine.status == "pending",
                    Machine.hypervisor_id.is_not(None),
                    Machine.created_at < limite,
                )
            ).one()
    except Exception:
        # Une sonde ne doit jamais faire tomber /health : le champ `db` dit deja
        # que la base est inaccessible, et c'est lui qui porte cette cause-la.
        return 0


# Types de stockage Proxmox capables de porter un qcow2. Les autres (RBD, LVM-thin,
# ZFS…) n'acceptent que du raw, et leur passer `format=qcow2` fait échouer la
# création de la VM — Lab_CEPH sur le cluster Site-C est précisément dans ce cas.
_STORAGE_TYPES_FICHIER = {"dir", "nfs", "cifs", "glusterfs", "cephfs"}


def _suffixe_format(storages: list[dict], nom: str) -> str:
    """Renvoie ',format=qcow2' si le stockage sait le porter, sinon ''."""
    st = next((s for s in storages if s.get("storage") == nom), None)
    return ",format=qcow2" if st and st.get("type") in _STORAGE_TYPES_FICHIER else ""


async def _ensure_winpe_iso(h: Hypervisor, node: str, storages: list[dict]) -> str:
    """
    Garantit que l'ISO WinPE est présente ET à jour sur `node`, et renvoie son volid.

    Il n'existe pas de stockage d'ISO partagé sur ces clusters (Lab_CEPH est du RBD,
    qui ne stocke pas d'ISO) : l'ISO doit exister sur CHAQUE nœud. On la fait donc
    télécharger par le nœud lui-même (`download-url`), ce qui contourne le
    téléversement par ticket que les jetons d'API ne savent pas faire.

    La comparaison de taille n'est pas du zèle : rien ne régénère l'ISO quand
    `boot.wim` change, et une ISO périmée déploierait silencieusement l'ancien WinPE
    — exactement le scénario du Caddyfile installé resté figé au 21/07.
    """
    import urllib.parse

    etat = etat_iso_winpe()
    if etat == "absente":
        raise HTTPException(status_code=500, detail=(
            f"ISO WinPE introuvable sur OSIRIS ({WINPE_ISO_PATH}). La construire depuis "
            "backend/static/winpe/ avant de déployer une VM Windows."))
    if etat == "perimee":
        # Refus délibéré : téléverser cette ISO déploierait l'ancien WinPE sans
        # que rien ne le signale, et le déploiement paraîtrait réussi.
        raise HTTPException(status_code=500, detail=(
            "L'ISO WinPE est plus ancienne que boot.wim : elle ne peut pas le contenir. "
            "La déployer installerait l'ancien WinPE sans erreur visible. "
            "Reconstruire l'ISO depuis backend/static/winpe/ (cf. README)."))
    taille_locale = os.path.getsize(WINPE_ISO_PATH)

    candidats = [s["storage"] for s in storages
                 if s.get("active") and "iso" in (s.get("content") or "")]
    if not candidats:
        raise HTTPException(status_code=502, detail=(
            f"Aucun stockage acceptant les ISO sur le nœud {node} — activer le contenu "
            "« ISO image » sur un stockage de ce nœud."))
    # « local » d'abord : c'est le stockage d'ISO par défaut de Proxmox.
    storage = "local" if "local" in candidats else candidats[0]
    volid = f"{storage}:iso/{WINPE_ISO_NAME}"

    contenu = await _proxmox_get(
        h, f"/api2/json/nodes/{node}/storage/{storage}/content?content=iso")
    presente = next((i for i in (contenu or []) if i.get("volid") == volid), None)
    if presente and int(presente.get("size") or 0) == taille_locale:
        return volid
    if presente:
        # Taille différente = ISO périmée, et `download-url` refuse d'écraser.
        await _proxmox_delete(
            h, f"/api2/json/nodes/{node}/storage/{storage}/content/"
               f"{urllib.parse.quote(volid, safe='')}")

    osiris_url = (h.callback_url or OSIRIS_BASE_URL).rstrip("/")
    try:
        upid = await _proxmox_post(
            h, f"/api2/json/nodes/{node}/storage/{storage}/download-url",
            {"content": "iso", "filename": WINPE_ISO_NAME,
             "url": f"{osiris_url}/static/{WINPE_ISO_NAME}"})
    except HTTPException as e:
        # Les deux causes réelles sont invisibles dans le message de Proxmox, qui se
        # contente d'un « Permission check failed ». Les nommer évite la demi-journée
        # de recherche qu'a coûtée le même silence côté Caddy.
        raise HTTPException(status_code=502, detail=(
            f"Dépôt de l'ISO WinPE refusé sur {node}/{storage} ({e.detail}). Il faut "
            "« Datastore.AllocateTemplate » sur le stockage ET « Sys.AccessNetwork » "
            "sur / pour le COMPTE Proxmox (rôle sur mesure : aucun rôle intégré ne "
            "porte Sys.AccessNetwork hors Administrator)."))

    # ~660 Mo à télécharger : les 120 s par défaut du clone sont trop courtes.
    try:
        await _proxmox_wait_task(h, node, str(upid), max_wait=600)
    except HTTPException as e:
        raise HTTPException(status_code=502, detail=(
            f"Téléchargement de l'ISO WinPE échoué sur {node} ({e.detail}). Vérifier "
            f"que le nœud atteint OSIRIS en HTTP sur {osiris_url} — c'est le nœud qui "
            "va chercher le fichier, un sens de trafic souvent fermé par le pare-feu."))
    return volid


async def _proxmox_wait_task(h: Hypervisor, node: str, upid: str, max_wait: int = 120) -> None:
    """Attend la fin d'une tâche Proxmox (polling toutes les 2 secondes)."""
    import asyncio, urllib.parse
    upid_encoded = urllib.parse.quote(upid, safe="")
    for _ in range(max_wait // 2):
        await asyncio.sleep(2)
        data = await _proxmox_get(h, f"/api2/json/nodes/{node}/tasks/{upid_encoded}/status")
        if data.get("status") == "stopped":
            if data.get("exitstatus") == "OK":
                return
            raise HTTPException(status_code=502, detail=f"Tâche Proxmox échouée : {data.get('exitstatus')}")
    raise HTTPException(status_code=504, detail="Timeout attente tâche Proxmox (clone VM)")


@app.get("/hypervisors", dependencies=[Depends(require_admin)])
def get_hypervisors():
    with Session(engine) as session:
        return [_hypervisor_dict(h) for h in session.exec(select(Hypervisor)).all()]


@app.post("/hypervisors", status_code=201)
def create_hypervisor(body: HypervisorCreate, current_user: User = Depends(require_admin)):
    data = body.model_dump()
    if data.get("token_secret"):
        data["token_secret"] = encrypt(data["token_secret"])
    data["ca_cert"] = _valider_autorite(data.get("ca_cert"))
    data["ssh_root_keys"] = valider_cles_ssh(data.get("ssh_root_keys"), "Clés SSH root du site")
    with Session(engine) as session:
        h = Hypervisor(**data)
        session.add(h)
        _log(session, current_user, "create_hypervisor", details={"name": body.name, "url": body.url})
        session.commit()
        session.refresh(h)
        return _hypervisor_dict(h)


@app.patch("/hypervisors/{hv_id}")
def update_hypervisor(hv_id: int, patch: HypervisorPatch, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        h = session.get(Hypervisor, hv_id)
        if not h:
            raise HTTPException(status_code=404, detail="Hyperviseur introuvable")
        data = patch.model_dump(exclude_unset=True)
        if "ca_cert" in data:
            data["ca_cert"] = _valider_autorite(data["ca_cert"])
        if "ssh_root_keys" in data:
            data["ssh_root_keys"] = valider_cles_ssh(data["ssh_root_keys"], "Clés SSH root du site")
        # `_hypervisor_dict` masque le secret en « *** » : un client qui relit la
        # fiche puis la renvoie telle quelle chiffrerait ces trois étoiles, et OSIRIS
        # perdrait l'accès à l'hyperviseur — panne muette, dont la cause serait
        # invisible dans la fiche (le champ paraît rempli). Vide ou masqué = on n'y
        # touche pas ; c'est le seul champ dont on ne peut pas relire la valeur.
        if data.get("token_secret") in ("", "***", None):
            data.pop("token_secret", None)
        elif "token_secret" in data:
            data["token_secret"] = encrypt(data["token_secret"])
        for field, value in data.items():
            setattr(h, field, value)
        session.add(h)
        _log(session, current_user, "update_hypervisor", details={"id": hv_id})
        session.commit()
        session.refresh(h)
        return _hypervisor_dict(h)


@app.delete("/hypervisors/{hv_id}", status_code=204)
def delete_hypervisor(hv_id: int, current_user: User = Depends(require_admin)):
    with Session(engine) as session:
        h = session.get(Hypervisor, hv_id)
        if not h:
            raise HTTPException(status_code=404, detail="Hyperviseur introuvable")
        _log(session, current_user, "delete_hypervisor", details={"name": h.name})
        session.delete(h)
        session.commit()


# ── Aiguillage par type d'hyperviseur ─────────────────────────────────────────
# `Hypervisor.type` existait depuis le début mais n'était lu NULLE PART : toutes
# les routes appelaient Proxmox en dur. Ce module d'aiguillage est désormais le
# seul endroit où l'on choisit l'implémentation — en ajouter une revient à écrire
# une classe et une entrée dans `_PROVIDERS`.
#
# Le vocabulaire reste celui de Proxmox (« nœud », « stockage »), parce que c'est
# celui de l'UI : côté vSphere, un nœud est un cluster et un stockage un datastore.

class ProxmoxProvider:
    """Hyperviseur Proxmox VE, piloté par jeton d'API."""

    label = "Proxmox VE"

    @staticmethod
    async def adresses_de_la_carte(h: Hypervisor, node: str, vm_id: int, mac_plain: str) -> list[str]:
        """IPv4 que l'agent invité voit sur la carte de CETTE MAC. Filtrer par la
        MAC de la fiche vaut contrôle d'identité : une VM étrangère ne la porte pas.
        Sans agent, Proxmox répond en erreur : l'appelant retombe sur la suite."""
        rep = await _proxmox_get(h, f"/api2/json/nodes/{node}/qemu/{vm_id}/agent/network-get-interfaces")
        return [a["ip-address"] for itf in (rep or {}).get("result", [])
                if (itf.get("hardware-address") or "").lower().replace(":", "") == mac_plain
                for a in itf.get("ip-addresses", [])
                if a.get("ip-address-type") == "ipv4" and not a.get("ip-address", "").startswith("127.")]

    @staticmethod
    async def test(h: Hypervisor) -> dict:
        version = await _proxmox_get(h, "/api2/json/version")
        return {
            "ok": True,
            "type": h.type,
            "version": version.get("version", "?"),
            "proxmox_version": version.get("version", "?"),   # compat UI
            "nodes": await ProxmoxProvider.list_nodes(h),
            "storages": await ProxmoxProvider.list_cluster_storages(h),
        }

    @staticmethod
    async def list_all_templates(h: Hypervisor) -> list[dict]:
        """
        Templates de TOUT le cluster, avec le nœud qui détient chacun.

        La liste par nœud enfermait le formulaire : un template posé sur un nœud
        n'était proposé que si l'on avait choisi ce nœud-là, alors que son disque
        est lisible par tous quand le stockage est partagé. On liste donc à
        l'échelle du cluster, et `_cloner_template` se charge d'adresser le bon
        nœud puis de poser la VM là où l'opérateur l'a demandé.
        """
        res = await _proxmox_get(h, "/api2/json/cluster/resources?type=vm")
        modeles = [v for v in (res or []) if v.get("template") == 1]
        # L'UUID SMBIOS n'est pas dans la liste du cluster : une lecture de config
        # par modèle, en parallèle. Ils se comptent sur les doigts d'une main.
        configs = await asyncio.gather(*[
            _config_vm(h, v.get("node", ""), int(v["vmid"])) for v in modeles])
        return sorted(
            [
                {
                    "vmid":      int(v["vmid"]),
                    "name":      v.get("name", f"VM {v['vmid']}"),
                    "node":      v.get("node", ""),
                    "status":    v.get("status", "unknown"),
                    "cores":     v.get("maxcpu", 0),
                    "maxmem_gb": round(v.get("maxmem", 0) / 1073741824, 1),
                    "uuid":      _uuid_smbios(cfg),
                    # ostype : « win11 », « win10 »… ou « l26 ». Absent = inconnu.
                    "famille":   ("windows" if str((cfg or {}).get("ostype", "")).startswith("win")
                                  else "linux" if (cfg or {}).get("ostype") else ""),
                }
                for v, cfg in zip(modeles, configs)
            ],
            key=lambda d: d["vmid"],
        )

    @staticmethod
    async def list_cluster_storages(h: Hypervisor) -> list[dict]:
        """
        Stockages du cluster où OSIRIS peut écrire, avec leur remplissage.

        Volontairement séparé de `list_nodes` : Proxmox donne bien un `maxdisk`
        par nœud, mais c'est la RACINE de l'hyperviseur, pas l'endroit où
        atterrissent les VM. Sur Site-B, cette racine annonce 446 Go quand le Ceph
        qui porte réellement les disques en offre 17 To — l'afficher là tromperait.

        `cluster/resources` répond UNE LIGNE PAR NŒUD, y compris pour un stockage
        partagé : un Ceph apparaît quatre fois sur un cluster de quatre nœuds. On
        replie donc les partagés en une seule entrée — quatre lignes laisseraient
        croire à quatre réserves distinctes là où il n'y en a qu'une.

        Seuls les stockages qui accueillent des disques de VM (`images`) ou l'ISO
        WinPE (`iso`) sont retenus : un dépôt de sauvegarde n'est pas un endroit
        où OSIRIS crée quoi que ce soit, et l'y faire figurer noierait le reste.
        """
        res = await _proxmox_get(h, "/api2/json/cluster/resources?type=storage")
        utiles: list[dict] = []
        vus: set = set()
        for s in res or []:
            roles = {r.strip() for r in (s.get("content") or "").split(",")} & {"images", "iso"}
            if not roles:
                continue
            partage = s.get("shared") == 1
            cle = (s.get("storage"), "" if partage else s.get("node", ""))
            if cle in vus:
                continue
            vus.add(cle)
            total, utilise = s.get("maxdisk") or 0, s.get("disk") or 0
            utiles.append({
                "storage":  s.get("storage", "?"),
                "node":     "" if partage else s.get("node", ""),
                "type":     s.get("plugintype", "?"),
                "shared":   partage,
                "online":   s.get("status") == "available",
                "total_gb": round(total / 1073741824, 1),
                "avail_gb": round((total - utilise) / 1073741824, 1),
                "used_pct": round(utilise / total * 100, 1) if total else 0.0,
                "roles":    sorted(roles),
            })
        return sorted(utiles, key=lambda d: (d["storage"], d["node"]))

    @staticmethod
    async def list_nodes(h: Hypervisor) -> list[dict]:
        nodes = await _proxmox_get(h, "/api2/json/nodes")
        return [
            {
                "node":       n["node"],
                "status":     n.get("status", "unknown"),
                "cpu":        round(n.get("cpu", 0) * 100, 1),
                "maxcpu":     n.get("maxcpu", 0),
                "mem_gb":     round(n.get("mem", 0) / 1073741824, 1),
                "maxmem_gb":  round(n.get("maxmem", 0) / 1073741824, 1),
            }
            for n in nodes
        ]

    @staticmethod
    async def list_storages(h: Hypervisor, node: str) -> list[dict]:
        storages = await _proxmox_get(h, f"/api2/json/nodes/{node}/storage")
        return [
            {
                "storage":   s["storage"],
                "type":      s.get("type", "?"),
                "active":    s.get("active", 0) == 1,
                "avail_gb":  round(s.get("avail", 0) / 1073741824, 1),
                "total_gb":  round(s.get("total", 0) / 1073741824, 1),
                "content":   s.get("content", ""),
                # Partagé (Ceph, NFS…) : la VM pourra changer de nœud. Un
                # stockage local l'enferme sur celui où elle naît.
                "shared":    s.get("shared") == 1,
            }
            for s in storages
            if "images" in s.get("content", "")  # ceux qui acceptent des disques VM
        ]

    @staticmethod
    async def list_networks(h: Hypervisor, node: str) -> list[dict]:
        # `cidr` et `gateway` arrivent dans la MÊME réponse : les exposer ne coûte
        # aucun appel de plus et donne au formulaire de quoi proposer un adressage.
        # Ils sont vides sur la plupart des bridges — un bridge ne porte d'adresse
        # que si le nœud est lui-même sur ce VLAN. Voir `_defauts_reseau`.
        #
        # Un bond n'est pas proposé : la carte d'une VM se branche sur un bridge,
        # jamais directement sur un bond — le choisir ne pouvait qu'échouer.
        networks = await _proxmox_get(h, f"/api2/json/nodes/{node}/network")
        return [
            {
                "iface":    n["iface"],
                "type":     n.get("type", "?"),
                "address":  n.get("address") or "",
                "cidr":     n.get("cidr") or "",
                "gateway":  n.get("gateway") or "",
                "comments": " ".join((n.get("comments") or "").split()),
                # Le nœud a sa propre adresse sur ce bridge : c'est un réseau qui
                # le fait fonctionner (Ceph, sauvegarde, administration), pas un
                # réseau de machines. Voir `_reserve_reseau`.
                "hyperviseur": bool(n.get("address") or n.get("cidr")),
            }
            for n in networks
            if n.get("type") == "bridge"
        ]

    @staticmethod
    async def adresses_sur_reseau(h: Hypervisor, pont: str) -> dict:
        return _adresses_du_reseau(await _inventaire_proxmox(h), pont)

    @staticmethod
    async def inventaire(h: Hypervisor) -> list[dict]:
        return await _inventaire_proxmox(h)

    @staticmethod
    async def reseaux_utilises(h: Hypervisor) -> set[str]:
        """Les ponts où au moins une VM est branchée. La configuration suffit :
        l'agent de chaque VM ne dirait rien de plus, et coûterait l'essentiel."""
        return {c["reseau"] for vm in await _inventaire_proxmox(h, avec_agent=False) for c in vm["cartes"]}

    @staticmethod
    async def list_templates(h: Hypervisor, node: str) -> list[dict]:
        vms = await _proxmox_get(h, f"/api2/json/nodes/{node}/qemu")
        return [
            {
                "vmid":      int(v["vmid"]),
                "name":      v.get("name", f"VM {v['vmid']}"),
                "status":    v.get("status", "unknown"),
                "cores":     v.get("cpus", 0),
                "maxmem_gb": round(v.get("maxmem", 0) / 1073741824, 1),
            }
            for v in vms
            if v.get("template") == 1
        ]

    @staticmethod
    def generate_mac() -> str:
        """MAC dans la plage « locally administered » (02:…), libre d'usage."""
        return "02" + secrets.token_bytes(5).hex()

    @staticmethod
    async def next_vm_id(h: Hypervisor) -> int:
        data = await _proxmox_get(h, "/api2/json/cluster/nextid")
        return int(data) if isinstance(data, (str, int)) else int(data.get("nextid", 100))

    @staticmethod
    async def provision_vm(h: Hypervisor, body, vm_id: int, mac_colons: str,
                           mac_plain: str, user_data: str = "",
                           render_user_data=None, jeton: str = "") -> Optional[dict]:
        await _provision_vm(h, body, vm_id, mac_colons, mac_plain, user_data, jeton)
        # Identifiant et MAC étaient connus d'avance ; l'UUID, non — c'est Proxmox
        # qui le génère. On le relit pour l'ancrer dans la fiche : sans lui, toute
        # vérification ultérieure retombe sur le nom, bien plus fragile.
        return {"vm_id": vm_id, "vm_uuid": _uuid_smbios(await _config_vm(h, body.node, vm_id))}

    @staticmethod
    async def destroy_vm(h: Hypervisor, node: str, vm_id: int,
                         nom_attendu: str = "", strict: bool = False) -> None:
        await _destroy_vm_quietly(h, node, vm_id, nom_attendu, strict=strict)


_PROVIDERS = {
    "proxmox": ProxmoxProvider,
    "vsphere": vsphere.VSphereProvider,
}


def _provider(h: Hypervisor):
    provider = _PROVIDERS.get((h.type or "proxmox").lower())
    if not provider:
        raise HTTPException(
            status_code=400,
            detail=f"Type d'hyperviseur non supporté : {h.type} "
                   f"(connus : {', '.join(sorted(_PROVIDERS))})",
        )
    return provider


def _get_hypervisor(hv_id: int) -> Hypervisor:
    with Session(engine) as session:
        h = session.get(Hypervisor, hv_id)
        if not h:
            raise HTTPException(status_code=404, detail="Hyperviseur introuvable")
        return h


@app.post("/hypervisors/{hv_id}/test")
async def test_hypervisor(hv_id: int, _: User = Depends(require_admin)):
    """Teste la connexion à l'hyperviseur et retourne sa version + ses nœuds."""
    h = _get_hypervisor(hv_id)
    return await _provider(h).test(h)


@app.get("/hypervisors/{hv_id}/nodes")
async def get_hypervisor_nodes(hv_id: int, _: User = Depends(require_admin)):
    """Nœuds (Proxmox) ou clusters (vSphere) avec leurs ressources, en direct."""
    h = _get_hypervisor(hv_id)
    return await _provider(h).list_nodes(h)


@app.get("/hypervisors/{hv_id}/nodes/{node}/storages")
async def get_node_storages(hv_id: int, node: str, _: User = Depends(require_admin)):
    """Stockages acceptant des disques de VM (pools Proxmox / datastores vSphere)."""
    h = _get_hypervisor(hv_id)
    return await _provider(h).list_storages(h, node)


def _options_carte(valeur: str) -> dict:
    """« virtio=02:AB:…,bridge=vmbr320,firewall=1 » → {"virtio": "02:ab:…", "bridge": …}.
    La première clé d'une carte QEMU est son modèle, valant la MAC ; celle d'un
    conteneur est `name`, la MAC y est `hwaddr`."""
    opts = {}
    for morceau in (valeur or "").split(","):
        cle, _, val = morceau.partition("=")
        opts[cle.strip()] = val.strip()
    return opts


def _cartes_sur_pont(cfg: dict, pont: str) -> dict[str, dict]:
    """Les cartes d'une VM ou d'un conteneur branchées sur `pont`, par indice
    (« net0 » → "0"), avec leur MAC et, pour un conteneur, l'IP déclarée."""
    cartes = {}
    for cle, valeur in (cfg or {}).items():
        if not re.fullmatch(r"net\d+", cle):
            continue
        opts = _options_carte(str(valeur))
        if opts.get("bridge") != pont:
            continue
        mac = opts.get("hwaddr") or next(
            (v for k, v in opts.items() if re.fullmatch(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", v.lower())), "")
        cartes[cle[3:]] = {"mac": mac.lower(), "ip": opts.get("ip", "")}
    return cartes


def _ip_declaree(valeur: str) -> str:
    """« ip=192.0.2.10/24,gw=… » → « 192.0.2.10 » ; « dhcp », vide → « »."""
    ip = _options_carte(valeur).get("ip", "") if "=" in (valeur or "") else valeur or ""
    ip = ip.split("/")[0].strip()
    return ip if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip) else ""


async def _inventaire_proxmox(h: Hypervisor, avec_agent: bool = True) -> list[dict]:
    """Toutes les VM et conteneurs du cluster, avec chaque carte réseau et ses IPv4.

    Lecture seule. Par carte, deux sources :
    - l'agent invité (ce que la VM porte VRAIMENT), rattaché à la carte par sa
      MAC — le 172.17.0.1 d'un Docker n'appartient à aucune carte et ne compte pas ;
    - la configuration (`ipconfigN` cloud-init, `ip=` d'un conteneur) : ce qui
      est DÉCLARÉ, seule source quand l'agent manque ou que la VM est éteinte."""
    import asyncio
    ressources = await _proxmox_get(h, "/api2/json/cluster/resources?type=vm") or []
    limite = asyncio.Semaphore(8)

    async def lire(v: dict) -> Optional[dict]:
        genre = v.get("type", "qemu")
        base = f"/api2/json/nodes/{v.get('node')}/{genre}/{v.get('vmid')}"
        async with limite:
            try:
                cfg = await _proxmox_get(h, f"{base}/config")
            except Exception:
                return None
            cartes = {}
            for cle, valeur in (cfg or {}).items():
                if re.fullmatch(r"net\d+", cle):
                    opts = _options_carte(str(valeur))
                    if opts.get("bridge"):
                        cartes[cle[3:]] = opts["bridge"]
            ips: dict[str, dict[str, str]] = {idx: {} for idx in cartes}
            macs: dict[str, str] = {}
            for idx, pont in cartes.items():
                carte = _cartes_sur_pont(cfg, pont).get(idx, {})
                macs[carte.get("mac", "")] = idx
                for ip in (_ip_declaree(carte.get("ip", "")), _ip_declaree(str(cfg.get(f"ipconfig{idx}", "")))):
                    if ip:
                        ips[idx].setdefault(ip, "configuration")
            if avec_agent and genre == "qemu" and v.get("status") == "running" and cartes:
                try:
                    rep = await _proxmox_get(h, f"{base}/agent/network-get-interfaces")
                    for itf in (rep or {}).get("result", []):
                        idx = macs.get((itf.get("hardware-address") or "").lower())
                        if idx is None:
                            continue
                        for a in itf.get("ip-addresses", []):
                            if a.get("ip-address-type") == "ipv4":
                                ips[idx][a["ip-address"]] = "agent"
                except Exception:
                    pass   # pas d'agent : on garde ce qui est déclaré
            return {
                "vmid": v.get("vmid"),
                "nom": cfg.get("name") or cfg.get("hostname") or f"VM {v.get('vmid')}",
                "noeud": v.get("node", ""),
                "etat": "allumee" if v.get("status") == "running" else "eteinte",
                "genre": "conteneur" if genre == "lxc" else "vm",
                "cartes": [{"reseau": cartes[idx],
                            "ips": [{"ip": ip, "source": src} for ip, src in ips[idx].items()]}
                           for idx in sorted(cartes, key=int)],
            }

    lues = await asyncio.gather(*(lire(v) for v in ressources if not v.get("template")))
    return sorted((r for r in lues if r), key=lambda r: r["nom"].lower())


def _adresses_du_reseau(inventaire: list[dict], reseau: str) -> dict:
    """Les adresses utilisées sur un réseau, tirées de l'inventaire : UNE lecture,
    pour que la liste du formulaire et l'écran Inventaire ne puissent diverger.
    Une VM branchée ici dont on ne sait rien est listée à part : inconnue ne
    veut pas dire libre."""
    adresses, sans = [], []
    for vm in inventaire:
        cartes = [c for c in vm["cartes"] if c["reseau"] == reseau]
        if not cartes:
            continue
        ips = {a["ip"]: a["source"] for c in cartes for a in c["ips"]}
        if not ips:
            sans.append(vm["nom"])
        adresses += [{"ip": ip, "vm": vm["nom"], "source": src} for ip, src in ips.items()]
    adresses.sort(key=lambda a: tuple(int(o) for o in a["ip"].split(".")))
    return {"adresses": adresses, "sans_adresse": sorted(sans)}


def _reserve_reseau(n: dict, utilises: set | frozenset = frozenset()) -> str:
    """Pourquoi un réseau n'est pas proposé d'office à une VM : « » s'il l'est.

    La liste d'un nœud mêle les réseaux des machines et ceux qui font tourner
    l'hyperviseur. Un nouveau venu prend le premier nom rassurant — et une VM
    branchée sur le réseau Ceph démarre, n'obtient rien, et reste muette.

    Le tri porte sur ce que FAIT le réseau, jamais sur une liste de noms :
    - « hyperviseur » : il y a sa propre adresse (bridge adressé sur Proxmox,
      adaptateur VMkernel sur vSphere) ET aucune VM n'y vit — stockage,
      sauvegarde, migration. Un futur réseau de ce genre sera reconnu quel que
      soit son nom. La seconde condition vient de l'inventaire : sur un cluster,
      le réseau d'administration porte à la fois le nœud et six VM (vu le
      25/09) — le masquer cachait le réseau le plus utilisé ;
    - « pxe » : rien dans l'API ne distingue un réseau d'amorçage d'un VLAN
      client, sauf le libellé que l'exploitant lui a donné. Une VM qui y
      démarrerait recevrait l'installeur de CE réseau, pas celui d'OSIRIS.
    Rien n'est retiré : le formulaire les garde derrière une case à cocher."""
    if n.get("hyperviseur") and n.get("iface") not in utilises:
        return "hyperviseur"
    if "pxe" in f"{n.get('iface', '')} {n.get('comments', '')}".lower():
        return "pxe"
    return ""


@app.get("/hypervisors/{hv_id}/inventory")
async def get_inventory(hv_id: int, _: User = Depends(require_admin)):
    """Toutes les VM de l'hyperviseur, leurs réseaux et leurs adresses. Lecture seule.

    `osiris` : le nom de la fiche OSIRIS qui porte cette VM, ou « » pour une VM
    posée à la main — c'est ce qui distingue, dans une liste de cinquante, les
    machines dont OSIRIS répond de celles qu'il ne fait que voir."""
    h = _get_hypervisor(hv_id)
    vms = await _provider(h).inventaire(h)
    with Session(engine) as session:
        fiches = {m.proxmox_vm_id: m.hostname for m in session.exec(
            select(Machine).where(Machine.hypervisor_id == hv_id, Machine.proxmox_vm_id > 0)).all()}
    return [{**vm, "osiris": fiches.get(vm["vmid"], "")} for vm in vms]


@app.get("/hypervisors/{hv_id}/network-usage")
async def get_network_usage(hv_id: int, bridge: str, _: User = Depends(require_admin)):
    """Adresses déjà utilisées sur un réseau, d'après l'hyperviseur (toutes VM).

    Lecture seule. Séparé de `network-defaults` : lire chaque VM prend quelques
    secondes, et la passerelle ne doit pas les attendre."""
    h = _get_hypervisor(hv_id)
    return await _provider(h).adresses_sur_reseau(h, bridge)


@app.get("/hypervisors/{hv_id}/nodes/{node}/networks")
async def get_node_networks(hv_id: int, node: str, _: User = Depends(require_admin)):
    """Réseaux disponibles (bridges Proxmox / port groups vSphere)."""
    h = _get_hypervisor(hv_id)
    reseaux = await _provider(h).list_networks(h, node)
    utilises = await _provider(h).reseaux_utilises(h) if any(n.get("hyperviseur") for n in reseaux) else set()
    return [{**n, "reserve": _reserve_reseau(n, utilises)} for n in reseaux]


def _defauts_reseau(bridge: dict, deja_deployees: list) -> dict:
    """Ce qu'on peut affirmer de l'adressage d'un réseau, et d'où on le tient.

    Le formulaire de création demandait adresse, passerelle et DNS sans jamais rien
    proposer. Or seule l'adresse appartient à la machine : la passerelle et le DNS
    sont des propriétés du RÉSEAU, identiques pour toutes les VM qui y sont
    raccordées. Les retaper de mémoire à chaque déploiement, c'est offrir une prise
    à la faute de frappe là où elle coûte le plus cher — une passerelle erronée ne
    fait échouer aucun appel, la VM démarre, ne route nulle part, et reste « en
    attente » sans un mot d'explication.

    Deux sources, dans cet ordre :

    1. **Le bridge lui-même**, lu en direct sur l'hyperviseur. Autoritaire, jamais
       périmé — mais muet la plupart du temps : un bridge ne porte une adresse que
       si le NŒUD est lui-même sur ce VLAN, ce qui est l'exception. Les réseaux de
       VM, eux, ne sont généralement que commutés.
    2. **Ce qu'OSIRIS a déjà déployé sur ce même réseau.** La seule source qui
       reste pour les bridges sans adresse, et la seule, tout court, pour le DNS.

    Ce qu'on ne fait PAS : proposer une adresse IP. OSIRIS ne voit que ses propres
    fiches — il ignore tout des machines posées à la main, et une adresse « libre »
    à ses yeux peut très bien être déjà prise. On rend donc le réseau, le préfixe et
    les adresses qu'on sait occupées : de quoi choisir en connaissance de cause,
    sans jamais désigner un numéro dont on ne répond pas.

    Le DNS du NŒUD est écarté délibérément. Il existe, l'API le donne, et c'est un
    piège : un résolveur public y est courant, alors qu'une VM qui doit rejoindre un
    domaine Active Directory a besoin des contrôleurs de ce domaine. Le proposer
    ferait échouer la jonction, avec la caution d'OSIRIS.
    """
    import ipaddress

    origines: dict[str, str] = {}
    reseau, prefixe, passerelle, dns = "", 0, "", ""

    if bridge.get("cidr"):
        try:
            iface = ipaddress.ip_interface(bridge["cidr"])
            reseau, prefixe = str(iface.network), iface.network.prefixlen
            origines["reseau"] = "bridge"
        except ValueError:
            pass
        if bridge.get("gateway"):
            passerelle = bridge["gateway"]
            origines["gateway"] = "bridge"

    # Les fiches sont fournies de la plus récente à la plus ancienne : la première
    # qui renseigne un champ gagne. Une valeur ancienne ne doit pas écraser celle
    # d'un déploiement qui a suivi une renumérotation du réseau.
    occupees: list[str] = []
    for m in deja_deployees:
        try:
            adresse = ipaddress.ip_interface(m.ip_cidr)
        except ValueError:
            continue
        if str(adresse.ip) not in occupees:
            occupees.append(str(adresse.ip))
        if not reseau:
            reseau, prefixe = str(adresse.network), adresse.network.prefixlen
            origines["reseau"] = "deploiement"
        if not passerelle and m.gateway:
            passerelle = m.gateway
            origines["gateway"] = "deploiement"
        if not dns and m.dns_servers:
            dns = m.dns_servers
            origines["dns_servers"] = "deploiement"

    return {
        "bridge":      bridge["iface"],
        "libelle":     bridge.get("comments", ""),
        "reseau":      reseau,
        "prefixe":     prefixe,
        "gateway":     passerelle,
        "dns_servers": dns,
        "origines":    origines,
        "occupees":    sorted(occupees, key=lambda a: tuple(int(x) for x in a.split(".")))
                       if all("." in a for a in occupees) else sorted(occupees),
    }


@app.get("/hypervisors/{hv_id}/nodes/{node}/network-defaults")
async def get_network_defaults(hv_id: int, node: str, bridge: str,
                               _: User = Depends(require_admin)):
    """Adressage connu du réseau choisi, pour préremplir le formulaire de création."""
    h = _get_hypervisor(hv_id)
    reseaux = await _provider(h).list_networks(h, node)
    fiche = next((n for n in reseaux if n["iface"] == bridge), None)
    if fiche is None:
        raise HTTPException(
            status_code=404,
            detail=f"Le réseau « {bridge} » n'existe pas sur le nœud {node}.")

    with Session(engine) as session:
        deja = session.exec(
            select(Machine)
            .where(Machine.hypervisor_id == hv_id,
                   Machine.vm_bridge == bridge,
                   Machine.ip_cidr != "")
            .order_by(Machine.id.desc())
        ).all()

    return _defauts_reseau(fiche, deja)


@app.get("/hypervisors/{hv_id}/folders")
async def list_hypervisor_folders(hv_id: int, _: User = Depends(require_admin)):
    """Dossiers où ranger une VM. Liste vide sur les hyperviseurs sans dossiers,
    pour que le formulaire interroge les deux de la même façon."""
    h = _get_hypervisor(hv_id)
    lister = getattr(_provider(h), "list_folders", None)
    return await lister(h) if lister else []


@app.get("/hypervisors/{hv_id}/templates")
async def get_hypervisor_templates(hv_id: int, _: User = Depends(require_admin)):
    """Templates de tout l'hyperviseur, avec le nœud de chacun.

    Remplace la liste par nœud dans le formulaire : le choix du template et celui
    du nœud d'accueil sont deux décisions distinctes dès lors que le stockage est
    partagé.
    """
    h = _get_hypervisor(hv_id)
    return _annoter_gabarits(await _provider(h).list_all_templates(h))


async def _uuid_du_modele(h: Hypervisor, vmid: int) -> str:
    modele = next((m for m in await _provider(h).list_all_templates(h) if int(m["vmid"]) == vmid), None)
    if not modele:
        raise HTTPException(status_code=404, detail="Modèle introuvable sur cet hyperviseur")
    uuid = (modele.get("uuid") or "").strip().lower()
    if not _UUID_RE.match(uuid):
        raise HTTPException(status_code=409, detail="L'hyperviseur ne donne pas d'UUID pour ce modèle")
    return uuid


@app.post("/hypervisors/{hv_id}/templates/{vmid}/osiris", status_code=204)
async def marquer_gabarit(hv_id: int, vmid: int, current_user: User = Depends(require_admin)):
    """Marque à la main un modèle comme gabarit OSIRIS.

    Pour les gabarits scellés avant que le scellement ne s'enregistre lui-même :
    sans ça, ils seraient tous refusés en clone nu alors qu'ils fonctionnent. Faute
    d'empreinte, leur agent est dit « inconnu », jamais « à jour ».
    """
    h = _get_hypervisor(hv_id)
    uuid = await _uuid_du_modele(h, vmid)
    with Session(engine) as session:
        if not session.exec(select(GabaritOsiris).where(GabaritOsiris.uuid.in_(_variantes_uuid(uuid)))).first():
            session.add(GabaritOsiris(uuid=uuid))
        _log(session, current_user, "marquer_gabarit", details={"hypervisor_id": hv_id, "vmid": vmid})
        session.commit()
    return Response(status_code=204)


@app.delete("/hypervisors/{hv_id}/templates/{vmid}/osiris", status_code=204)
async def demarquer_gabarit(hv_id: int, vmid: int, current_user: User = Depends(require_admin)):
    """Retire la marque : le modèle redevient un modèle quelconque de l'hyperviseur."""
    h = _get_hypervisor(hv_id)
    uuid = await _uuid_du_modele(h, vmid)
    with Session(engine) as session:
        for g in session.exec(select(GabaritOsiris).where(GabaritOsiris.uuid.in_(_variantes_uuid(uuid)))).all():
            session.delete(g)
        _log(session, current_user, "demarquer_gabarit", details={"hypervisor_id": hv_id, "vmid": vmid})
        session.commit()
    return Response(status_code=204)


class GabaritLvmBody(SQLModel):
    lvm: bool


@app.put("/hypervisors/{hv_id}/templates/{vmid}/osiris/lvm", status_code=204)
async def declarer_gabarit_lvm(hv_id: int, vmid: int, body: GabaritLvmBody,
                               current_user: User = Depends(require_admin)):
    """Déclare (ou non) qu'un gabarit OSIRIS Linux porte le groupe LVM « osiris ».

    Rien, côté hyperviseur, ne le dit : c'est une propriété du disque, visible
    seulement de l'intérieur. Déclaré LVM, le gabarit se clone en UN disque à la
    taille du schéma, et le premier démarrage le découpe (cf. disques.py). Une
    déclaration fausse ne casse rien d'irréversible : le premier démarrage
    vérifie le groupe et, faute de le trouver, retombe sur l'ancien modèle."""
    h = _get_hypervisor(hv_id)
    uuid = await _uuid_du_modele(h, vmid)
    with Session(engine) as session:
        g = session.exec(select(GabaritOsiris).where(
            GabaritOsiris.uuid.in_(_variantes_uuid(uuid)))).first()
        if not g:
            raise HTTPException(status_code=409, detail=(
                "Ce modèle n'est pas un gabarit OSIRIS : le marquer d'abord comme tel."))
        if g.os == "windows":
            raise HTTPException(status_code=422, detail="Le découpage LVM ne concerne que Linux.")
        g.lvm = body.lvm
        session.add(g)
        _log(session, current_user, "gabarit_lvm",
             details={"hypervisor_id": hv_id, "vmid": vmid, "lvm": body.lvm})
        session.commit()
    return Response(status_code=204)


@app.get("/hypervisors/{hv_id}/nodes/{node}/templates")
async def get_node_templates(hv_id: int, node: str, _: User = Depends(require_admin)):
    """Templates clonables."""
    h = _get_hypervisor(hv_id)
    return await _provider(h).list_templates(h, node)


def _vm_supervisee(body: "VmCreateBody") -> bool:
    """Supervisée si on le demande ; sinon, seulement si elle a une organisation.

    Une VM de test, sans organisation, ne doit pas naître supervisée : le collecteur
    vient de l'hyperviseur, donc il existe toujours, et l'hôte créé dans Zabbix
    sonnait l'alerte sur une machine que personne ne suit.
    """
    return body.supervised if body.supervised is not None else bool(body.organization_id)


class VmCreateBody(SQLModel):
    # Identité OSIRIS
    hostname: str
    client: str
    os: str                          # "ubuntu" | "debian" | "windows"
    # Windows uniquement : type d'OS Proxmox. "win11" couvre Server 2022/2025 + Win10/11 ;
    # "win10" pour Server 2016/2019. Sans effet pour Linux.
    win_ostype: str = "win11"
    profile_id: Optional[int] = None
    organization_id: Optional[int] = None
    # None = décidé par l'organisation (cf. `_vm_supervisee`).
    supervised: Optional[bool] = None
    ou: str = ""
    # Ressources VM
    node: str                        # noeud Proxmox cible
    storage: str                     # pool de stockage (ex: local-lvm)
    bridge: str = "vmbr0"            # bridge réseau
    # vSphere uniquement : dossier d'accueil dans « VM et modèles ». Vide = racine
    # du datacenter. Sans ce choix, toutes les VM tombent en vrac à la racine d'un
    # vCenter par ailleurs rangé par clients. Sans effet sur Proxmox, qui n'a pas
    # de dossiers (son équivalent est le pool, déjà géré ailleurs).
    folder: str = ""
    vcpus: int = 2
    ram_mb: int = 2048               # RAM en Mo
    disk_gb: int = 20                # disque système (sur gabarit LVM : calculé, cf. root_gb)
    # Gabarit LVM uniquement (cf. disques.py) : taille de « / » et du swap. Le
    # disque système vaut alors la somme du schéma, et `disques` deviennent des
    # LV du même groupe. `root_gb` renseigné sur un gabarit qui n'est pas LVM est
    # refusé : ces tailles ne seraient appliquées par personne.
    root_gb: Optional[int] = None
    swap_gb: int = SWAP_GB_DEFAUT
    # Décidé par le SERVEUR d'après le gabarit, jamais par le client : un clone
    # LVM ne reçoit aucun disque séparé de l'hyperviseur.
    _lvm: bool = PrivateAttr(default=False)
    # Ancien champ unique : un disque monté sur /data. Encore accepté d'un client
    # qui ne connaît pas `disques` (il en devient le premier). Windows : seul
    # champ disponible pour l'instant.
    data_disk_gb: int = 0
    # Disques supplémentaires d'une VM Linux (cf. disques.py), jusqu'à 4.
    disques: list[DisqueVm] = []
    # Compte d'une personne précise sur cette VM Linux (cf. comptes.py). Optionnel.
    compte: Optional[CompteVm] = None
    # Adressage IP. Vide = DHCP. À renseigner sur les VLAN serveurs, qui n'ont
    # généralement pas de DHCP : sans adresse, la VM démarre et ne rappelle
    # jamais OSIRIS.
    ip_cidr: str = ""        # ex. "203.0.113.60/24"
    gateway: str = ""
    dns_servers: str = ""    # séparés par des virgules
    # Mode de boot :
    #  - pxe       : VM vierge amorcée sur le réseau OSIRIS (Linux) ou en CD WinPE (Windows).
    #  - template  : clone d'un template Proxmox, SANS injection (Windows sysprep, ou Linux nu).
    #                Le clone lit sa MAC et rappelle OSIRIS via l'agent cuit dans le template.
    #  - cloudinit : clone d'un template Linux AVEC injection cloud-init (user-data/snippet).
    boot_mode: str = "pxe"          # "pxe" | "template" | "cloudinit"
    # PXE : ISO a booter (ex: "local:iso/ubuntu-24.04.iso") — optionnel
    iso: str = ""
    # template / cloudinit : VMID du template Proxmox a cloner
    template_id: Optional[int] = None
    # Script de post-installation propre a CETTE VM, joue a la fin du premier
    # demarrage, apres celui du profil. Voir Machine.post_script.
    post_script: str = ""


class PartitionPreviewRequest(SQLModel):
    """Entrée de l'aperçu de partitionnement (formulaire de création de VM)."""
    root_gb: int = ROOT_GB_DEFAUT
    swap_gb: int = SWAP_GB_DEFAUT
    uefi: bool = True
    disques: list[DisqueVm] = []


@app.post("/vm/partition-preview", dependencies=[Depends(get_current_user)])
def vm_partition_preview(body: PartitionPreviewRequest):
    """Le schéma LVM résultant (tranches + taille totale du disque), pour l'aperçu
    en direct du formulaire. Réutilise la validation et le calcul du backend : ce
    que l'opérateur voit est EXACTEMENT ce qui sera provisionné."""
    valider_systeme(body.root_gb, body.swap_gb)
    extras = valider_disques(body.disques)
    return schema_partition(body.root_gb, body.swap_gb, extras, body.uefi)


def _decouper_en_lvm(body: "VmCreateBody", gabarit: Optional[dict]) -> None:
    """Clone d'un gabarit LVM : UN disque à la taille du schéma, découpé au premier
    démarrage. Ailleurs, `root_gb` est refusé plutôt qu'ignoré.

    La taille du disque système n'est plus saisie : c'est la somme de /boot, du
    swap, de « / » et des volumes — exactement l'aperçu du formulaire. Les
    `disques` restent sur la fiche (le premier démarrage en fait des LV) mais
    l'hyperviseur n'en crée aucun."""
    lvm = bool(body.os != "windows" and gabarit
               and (gabarit.get("osiris") or {}).get("lvm"))
    if not lvm:
        if body.root_gb is not None:
            raise HTTPException(status_code=409, detail=(
                "Ce gabarit n'est pas déclaré LVM (ou son état est illisible) : la taille "
                "de / et du swap n'y serait appliquée par personne. Recharger le formulaire, "
                "ou déclarer le gabarit LVM dans Infrastructure › Gabarits."))
        return
    if body.root_gb is None:
        raise HTTPException(status_code=422, detail=(
            "Ce gabarit est LVM : indiquer la taille de / (et du swap)."))
    valider_systeme(body.root_gb, body.swap_gb)
    body.disk_gb = schema_partition(body.root_gb, body.swap_gb,
                                    [d.model_dump() for d in body.disques])["total_gb"]
    body._lvm = True


def disques_hyperviseur(body) -> list[dict]:
    """Les disques que l'hyperviseur doit CRÉER : aucun pour un clone LVM, dont les
    volumes sont des LV du disque système."""
    if getattr(body, "_lvm", False):
        return []
    return [d.model_dump() if hasattr(d, "model_dump") else d
            for d in (getattr(body, "disques", None) or [])]


def _rollback_vm_machine(user: User, body, hv_id: int, vm_id: int,
                         mac: str, exc: Exception) -> None:
    """
    Retire la fiche d'une VM dont la création a échoué, en laissant l'audit.

    Best-effort par construction : on est déjà dans un chemin d'erreur, une
    exception ici masquerait la vraie.
    """
    try:
        with Session(engine) as session:
            machine = session.exec(select(Machine).where(Machine.mac == mac)).first()
            # On ne supprime que SI la fiche est bien celle qu'on vient de créer :
            # une fiche qui pointerait ailleurs appartient à quelqu'un d'autre.
            if machine and machine.proxmox_vm_id == vm_id:
                session.delete(machine)
            _log(session, user, "create_vm_failed", target_mac=mac, details={
                "hostname": body.hostname, "vm_id": vm_id, "node": body.node,
                "hypervisor_id": hv_id, "boot_mode": body.boot_mode,
                "error": str(exc)[:500], "vm_destroyed": True,
            })
            session.commit()
    except Exception:
        _hv_log.exception("Echec du nettoyage de la fiche de la VM %s", vm_id)


async def _destroy_vm_quietly(h: Hypervisor, node: str, vm_id: int,
                              nom_attendu: str = "", strict: bool = False) -> None:
    """Détruit une VM après un échec, sans jamais masquer l'erreur d'origine.

    Utilisé pour ne pas laisser de VM à moitié configurée sur l'hyperviseur : ses
    volumes bloqueraient la réutilisation de l'identifiant par `nextid`.

    `nom_attendu` est le DERNIER filet avant un `DELETE … ?purge=1`. Ce chemin est
    celui du rollback de création : il détruisait un NUMÉRO, sans vérifier que la
    VM portant ce numéro était bien celle qu'OSIRIS venait de créer. Or l'échec le
    plus banal du `POST /qemu` est précisément « VM déjà existante » — auquel cas
    le numéro appartient à quelqu'un d'autre, et le nettoyage purgeait la VM d'un
    tiers, arrêt franc compris (Proxmox refuse de détruire une VM allumée, mais on
    l'éteint juste avant). Un nom qui ne correspond pas ⇒ on ne touche à rien.

    `strict` : pour une suppression DEMANDÉE, l'échec doit remonter. Silencieux,
    il laissait la VM tourner sur l'hyperviseur pendant que l'appelant retirait
    sa fiche et annonçait « supprimée » — une VM orpheline, adresse IP comprise.
    """
    if nom_attendu:
        cfg = await _config_vm(h, node, vm_id)
        if cfg is None:
            _hv_log.info("VM %s absente du nœud %s : rien à nettoyer", vm_id, node)
            return
        nom_reel = str(cfg.get("name", "")).strip().lower()
        if nom_reel != nom_attendu.strip().lower():
            _hv_log.error(
                "NETTOYAGE REFUSÉ : la VM %s du nœud %s s'appelle « %s » et non "
                "« %s » — elle n'a pas été créée par ce déploiement, OSIRIS n'y "
                "touche pas. Cause la plus probable : ce numéro était déjà pris.",
                vm_id, node, nom_reel or "(sans nom)", nom_attendu)
            try:
                with Session(engine) as session:
                    _log_systeme(session, "vm_destruction_refusee", details={
                        "vm_id": vm_id, "node": node,
                        "hypervisor_id": h.id if h else None,
                        "nom_reel": nom_reel, "nom_attendu": nom_attendu,
                    })
                    session.commit()
            except Exception:
                _hv_log.exception("Refus de destruction non journalisé (VM %s)", vm_id)
            return

    # L'arrêt est ASYNCHRONE : Proxmox rend la main avec l'identifiant d'une
    # tâche, la VM tourne encore. Enchaîner le DELETE aussitôt le faisait
    # refuser (« VM is running - destroy failed ») — vu le 25/09 sur les deux
    # VM supprimées ce jour-là, restées allumées sans fiche.
    try:
        tache = await _proxmox_post(h, f"/api2/json/nodes/{node}/qemu/{vm_id}/status/stop")
        if isinstance(tache, str) and tache.startswith("UPID:"):
            await _proxmox_wait_task(h, node, tache)
    except Exception:
        pass   # la VM n'était probablement pas démarrée
    try:
        tache = await _proxmox_request(h, "DELETE", f"/api2/json/nodes/{node}/qemu/{vm_id}?purge=1")
        if isinstance(tache, str) and tache.startswith("UPID:"):
            await _proxmox_wait_task(h, node, tache)
        _hv_log.warning("VM %s détruite", vm_id)
    except Exception as exc:
        if strict:
            raise HTTPException(
                status_code=502,
                detail=f"La VM {vm_id} n'a pas pu être supprimée de l'hyperviseur "
                       f"({str(getattr(exc, 'detail', exc))[:200]}). Sa fiche est conservée.",
            ) from exc
        # Le nettoyage a échoué : on le signale fort, mais on laisse remonter
        # l'erreur d'origine, qui est celle qui intéresse l'appelant.
        _hv_log.error(
            "VM %s laissée sur l'hyperviseur %s — la supprimer à la main et libérer "
            "ses volumes (« pvesm free <storage>:vm-%s-cloudinit ») : %s",
            vm_id, node, vm_id, str(exc)[:200],
        )


def _resolve_profile_for_vm(body) -> Profile:
    """Profil d'une VM en cours de création : celui demandé, sinon le premier de l'OS."""
    with Session(engine) as session:
        profile = session.get(Profile, body.profile_id) if body.profile_id else None
        if not profile:
            profile = session.exec(select(Profile).where(Profile.os == body.os).order_by(Profile.id)).first()
    return profile or Profile(name="_fallback", os=body.os)


def _render_cloud_init_user_data(h: Hypervisor, body, mac_plain: str, jeton: str = "") -> str:
    """
    User-data cloud-init d'une VM à créer, indépendant de l'hyperviseur.

    Proxmox le dépose en snippet, vSphere l'injecte en `guestinfo` : même
    contenu, deux véhicules. L'URL de rappel est celle de l'hyperviseur quand
    elle est renseignée — une VM d'un autre site ne voit pas forcément OSIRIS
    à la même adresse que le réseau de déploiement.
    """
    profile_obj = _resolve_profile_for_vm(body)
    profile_tpl = _profile_for_template(profile_obj)
    linux_apps = []
    if profile_obj.app_ids:
        with Session(engine) as session:
            ids = [int(i) for i in profile_obj.app_ids.split(",") if i.strip().isdigit()]
            linux_apps = [a for a in session.exec(select(Application)).all()
                          if a.id in ids and a.apt_package]
    osiris_url = (h.callback_url or "").rstrip("/") \
        or os.environ.get("OSIRIS_BASE_URL", "http://osiris:8000")

    # Le script de premier démarrage voyage AVEC la VM, au lieu d'être téléchargé
    # au boot. Une machine qui ne joint pas OSIRIS — VLAN sans route de retour,
    # pare-feu, panne — se configurait alors à moitié : cloud-init posait bien le
    # hostname, le compte et les paquets, mais tout ce que porte ce script (volume
    # de données, agent Zabbix, jonction au domaine) était perdu avec le
    # téléchargement. Embarqué, il s'exécute quoi qu'il arrive ; seul le compte
    # rendu à OSIRIS dépend encore du réseau.
    with Session(engine) as session:
        org = (session.get(Organization, body.organization_id)
               if body.organization_id else None)
        zabbix = _zabbix_context(
            Machine(mac=mac_plain, hostname=body.hostname, os=body.os,
                    supervised=_vm_supervisee(body)),
            org, h,
        )
    firstboot = _firstboot_linux_content(
        hostname=body.hostname, mac=mac_plain, ou=body.ou,
        profile_ctx=profile_tpl, linux_apps=linux_apps,
        zabbix=zabbix, osiris_url=osiris_url,
        post_script=getattr(body, "post_script", "") or "",
        ip_attendue=getattr(body, "ip_cidr", "") or "",
        disques=[d.model_dump() if hasattr(d, "model_dump") else d for d in (getattr(body, "disques", None) or [])],
        compte=body.compte.model_dump() if getattr(body, "compte", None) else None,
        jeton=jeton,
        root_gb=body.root_gb if getattr(body, "_lvm", False) else None,
        swap_gb=getattr(body, "swap_gb", None) or SWAP_GB_DEFAUT,
        hyperviseur=h,
    )

    return jinja_env.get_template("cloud-init-user-data.j2").render(
        machine={"hostname": body.hostname, "password_hash": "", "mac": mac_plain},
        profile=profile_tpl,
        linux_apps=linux_apps,
        mac=mac_plain,
        osiris_url=osiris_url,
        # base64 : le script contient guillemets, apostrophes et sauts de ligne à
        # foison. L'inclure en clair dans du YAML demanderait une indentation
        # parfaite sur 300 lignes, et la moindre dérive casserait le cloud-init
        # entier sans rien dire.
        firstboot_b64=base64.b64encode(firstboot.encode()).decode(),
    )


def _valider_adressage(body) -> None:
    """
    Refuse un adressage mal formé AVANT de toucher à l'hyperviseur.

    Proxmox attend `ip=<adresse>/<préfixe>,gw=<passerelle>` et rejette une adresse
    nue. Sans ce contrôle, une adresse saisie sans son `/24` partait telle quelle :
    le clone réussissait, la configuration échouait juste après, et le rollback
    détruisait la VM qui venait de naître. Un aller-retour clone/destruction sur
    une infrastructure de production, pour une faute de frappe dans un formulaire.

    On vérifie aussi que la passerelle est DANS le réseau déclaré. Une passerelle
    hors sujet ne fait échouer aucun appel : la VM démarre, ne route nulle part, ne
    rappelle jamais OSIRIS, et reste « en attente » sans un mot d'explication —
    le symptôme le plus coûteux de toute la chaîne.

    Et l'on refuse une adresse fixe sans DNS, pour la même raison exactement : c'est
    le bail DHCP qui aurait fourni un résolveur, personne ne le remplace, et la VM
    se déclare pourtant déployée.
    """
    import ipaddress

    ip  = (body.ip_cidr or "").strip()
    gw  = (body.gateway or "").strip()
    dns = (body.dns_servers or "").strip()

    if not ip:
        if gw:
            raise HTTPException(status_code=400, detail=(
                f"Une passerelle ({gw}) sans adresse IP ne sert à rien : sans adresse, "
                f"la VM reste en DHCP et reçoit sa passerelle du serveur DHCP. "
                f"Renseigner une adresse, ou vider la passerelle."))
        return                                    # adressage DHCP : rien à valider

    if "/" not in ip:
        raise HTTPException(status_code=400, detail=(
            f"L'adresse « {ip} » doit porter son préfixe réseau, par exemple "
            f"« {ip}/24 ». Sans lui, l'hyperviseur ne sait pas quel est le réseau "
            f"et refuse la configuration."))
    try:
        interface = ipaddress.ip_interface(ip)
    except ValueError:
        raise HTTPException(status_code=400, detail=(
            f"L'adresse « {ip} » n'est pas une adresse réseau valide. Format attendu : "
            f"« 192.0.2.200/24 »."))

    if gw:
        try:
            passerelle = ipaddress.ip_address(gw)
        except ValueError:
            raise HTTPException(status_code=400, detail=(
                f"La passerelle « {gw} » n'est pas une adresse IP valide. Elle s'écrit "
                f"sans préfixe : « 192.0.2.1 »."))
        # Réseaux /31 et /32 exclus du contrôle : en point à point, la passerelle
        # est légitimement hors du réseau de l'interface.
        if interface.network.prefixlen < 31 and passerelle not in interface.network:
            raise HTTPException(status_code=400, detail=(
                f"La passerelle {gw} est hors du réseau {interface.network} déduit de "
                f"l'adresse. La VM démarrerait sans route utilisable et ne rappellerait "
                f"jamais OSIRIS — elle resterait « en attente » sans explication."))

    # Une adresse fixe SANS DNS produit une VM sans aucun résolveur : rien ne prend
    # le relais, puisque c'est justement le bail DHCP qui en aurait fourni un. Et la
    # panne ne se voit pas — la VM démarre, rappelle OSIRIS (joint par son adresse) et
    # passe « déployée ». Ce qui échoue ensuite ne passe que par des noms : `apt-get`,
    # donc les applications du profil et l'installation de l'agent de supervision. On
    # obtient une machine qui se déclare prête avec la moitié de son contenu absente.
    if not dns:
        raise HTTPException(status_code=400, detail=(
            f"L'adresse {ip} est fixe, mais aucun serveur DNS n'est renseigné : la VM "
            f"démarrerait sans le moindre résolveur. Elle rappellerait bien OSIRIS, qui "
            f"est joint par son adresse — mais tout ce qui passe par un nom échouerait "
            f"en silence, à commencer par l'installation des applications. Renseigner "
            f"un serveur DNS, ou vider l'adresse pour rester en DHCP."))

    for serveur in [x.strip() for x in dns.split(",") if x.strip()]:
        try:
            ipaddress.ip_address(serveur)
        except ValueError:
            raise HTTPException(status_code=400, detail=(
                f"« {serveur} » n'est pas une adresse de serveur DNS valide. Plusieurs "
                f"serveurs se séparent par des virgules : « 8.8.8.8, 1.1.1.1 »."))


def _refuser_vm_sans_acces(body, hyperviseur: Optional[Hypervisor] = None) -> None:
    """Refuse une VM dont le profil ne laisse aucune porte d'entrée.

    Une VM ne reçoit aucun mot de passe : sans clé SSH, sans domaine et sans root
    de secours, elle se déployait, se déclarait réussie, et personne ne pouvait
    y entrer. Vécu le 17/09. Mieux vaut un refus qui dit quoi corriger qu'une VM
    à détruire. Le contrôle post-déploiement « Accès à la machine » reste le
    filet : il mesure ce que le gabarit apporte en plus, ce qu'on ne sait pas ici.
    """
    profile = _resolve_profile_for_vm(body)
    # Les accès du SITE sont des portes au même titre que ceux du profil.
    if hyperviseur and body.os != "windows" and (
            (hyperviseur.ssh_root_keys or "").strip()
            or (hyperviseur.ssh_password_login and profile.default_user)):
        return
    with Session(engine) as session:
        alerte = _profile_summary(profile, session)["alerte"]
    if alerte:
        if profile.name == "_fallback":
            remede = f"Aucun profil n'existe pour « {body.os} » : en créer un avec une clé SSH."
        else:
            remede = (f"Ajouter une clé SSH ou le mot de passe root de secours au profil "
                      f"« {profile.name} », ou en choisir un autre.")
        raise HTTPException(status_code=400, detail=f"{alerte} {remede}")


@app.post("/hypervisors/{hv_id}/create-vm", status_code=201)
async def create_vm(hv_id: int, body: VmCreateBody, current_user: User = Depends(require_admin)):
    """
    Crée une VM sur Proxmox via PXE ou cloud-init (clone de template).
    - PXE : crée une VM vierge qui boote sur le réseau OSIRIS.
    - Cloud-init : clone un template existant, injecte le user-data via snippets Proxmox.
    """
    if body.boot_mode not in ("pxe", "template", "cloudinit"):
        raise HTTPException(status_code=400, detail="boot_mode invalide (pxe, template ou cloudinit)")
    if body.boot_mode in ("template", "cloudinit") and not body.template_id:
        raise HTTPException(status_code=400, detail=f"template_id requis pour le mode {body.boot_mode}")
    # cloud-init est spécifique Linux (user-data, apt). Windows se masterise en mode
    # `template` (clone d'un template sysprepé) ou se déploie en `pxe` (WinPE) ; il ne
    # passe jamais par cloud-init.
    if body.os == "windows" and body.boot_mode == "cloudinit":
        raise HTTPException(status_code=400, detail="cloud-init est Linux uniquement — pour Windows, utiliser « template » (clone sysprep) ou « pxe » (WinPE)")

    # Avant le moindre appel à l'hyperviseur : un adressage mal formé ne doit pas
    # coûter un clone puis une destruction.
    body.hostname = valider_hostname(body.hostname, body.os)
    body.client = valider_texte_libre(body.client, "Client")
    body.ou = valider_texte_libre(body.ou, "OU")
    _valider_adressage(body)
    with Session(engine) as session:
        _hv_acces = session.get(Hypervisor, hv_id)
        _exiger_licences(session, body.os, _resolve_profile_for_vm(body), body.organization_id)
    _refuser_vm_sans_acces(body, _hv_acces)
    # Disques : Linux seulement pour l'instant. Validés ICI, avant tout appel à
    # l'hyperviseur, et normalisés une fois : l'hyperviseur, la fiche et le
    # premier démarrage liront la même liste.
    if body.os == "windows":
        if body.disques:
            raise HTTPException(status_code=422, detail=(
                "Les disques multiples sont réservés à Linux pour l'instant : "
                "sous Windows, utiliser le disque de données unique."))
    else:
        body.disques = [DisqueVm(**d) for d in valider_disques(body.disques, body.data_disk_gb)]
        body.data_disk_gb = 0   # la liste fait foi
    # Compte de la VM : Linux seulement, et jamais le compte d'administration du
    # profil (sa clé écraserait celles de l'équipe).
    if body.os == "windows" and body.compte and (body.compte.nom.strip() or body.compte.cle_ssh.strip()):
        raise HTTPException(status_code=422, detail="Le compte de la VM est réservé à Linux pour l'instant.")
    if body.os != "windows":
        compte = valider_compte(body.compte, _resolve_profile_for_vm(body).default_user or "")
        body.compte = CompteVm(**compte) if compte else None

    with Session(engine) as session:
        h = session.get(Hypervisor, hv_id)
        if not h:
            raise HTTPException(status_code=404, detail="Hyperviseur introuvable")

    # Un clone NU ne reçoit aucune injection : c'est sa définition. Encore
    # faut-il que quelque chose, dans la VM, sache lire l'adresse qu'on veut lui
    # donner. Sur vSphere, `guestinfo` sert de canal et l'agent gravé le lit.
    # Sur Proxmox il n'existe aucun équivalent : l'adresse saisie était
    # simplement PERDUE — la VM démarrait en DHCP, ou sans rien du tout sur un
    # VLAN qui n'en a pas, et restait muette sans qu'aucune erreur ne soit levée.
    #
    # Refuser ici plutôt que créer une VM qui ne rappellera jamais : le clone nu
    # reste possible, il faut juste ne pas prétendre lui imposer une adresse.
    if ((h.type or "proxmox").lower() == "proxmox"
            and body.boot_mode == "template" and (body.ip_cidr or "").strip()):
        raise HTTPException(status_code=400, detail=(
            f"Un clone nu sur « {h.name} » ne peut pas recevoir d'adresse fixe : ce mode "
            f"n'injecte rien, et rien dans la VM ne saurait lire « {body.ip_cidr.strip()} ». "
            f"Choisir le mode « cloud-init », qui porte l'adressage, ou laisser l'adresse "
            f"vide pour laisser la machine en DHCP."))

    provider = _provider(h)

    # ── Le gros téléchargement AVANT de réserver un identifiant ────────────────
    # `_ensure_winpe_iso` dépose 660 Mo sur le nœud, avec 600 s d'attente. Tant
    # qu'il tournait APRÈS `next_vm_id`, il ouvrait une fenêtre de dix minutes
    # pendant laquelle le numéro attribué à ce déploiement restait libre du point
    # de vue de Proxmox : une VM créée à la main entre-temps le prenait, notre
    # `POST /qemu` échouait sur « already exists », et le rollback purgeait cette
    # VM-là. On sort donc l'ISO du chemin critique — l'appel est idempotent, celui
    # de `_provision_vm` le retrouvera déjà en place et rendra la main aussitôt.
    if body.os == "windows" and body.boot_mode == "pxe" and not body.iso \
            and (h.type or "proxmox").lower() == "proxmox":
        storages = await _proxmox_get(h, f"/api2/json/nodes/{body.node}/storage")
        await _ensure_winpe_iso(h, body.node, storages)

    # Identifiant de VM libre côté hyperviseur (0 sur vSphere, qui l'attribue lui-même)
    vm_id = await provider.next_vm_id(h)

    # MAC générée par le provider : chaque hyperviseur impose sa plage. VMware
    # n'accepte une MAC imposée que dans 00:50:56:00:00:00–00:50:56:3F:FF:FF ;
    # une MAC « locally administered » y serait refusée.
    mac_plain  = provider.generate_mac()
    mac_colons = ":".join(mac_plain[i:i + 2] for i in range(0, 12, 2))

    # Le user-data cloud-init est rendu ici, pour les deux hyperviseurs : Proxmox
    # le dépose en snippet, vSphere l'injecte en guestinfo. Même contenu.
    # Le jeton naît avec la VM et lui parvient par l'hyperviseur — guestinfo sur
    # vSphere, numéro de série SMBIOS sur Proxmox —, sans jamais transiter par le
    # réseau. Un tiers qui connaît la MAC n'obtient donc rien : l'agent présente
    # le jeton dès sa première demande.
    jeton_clair, jeton_hash = jetons.nouveau()
    # Clone d'un gabarit scellé avec l'agent ACTUEL : il lit son jeton, il devra
    # donc toujours le présenter. Un gabarit plus ancien ne le sait pas : sa VM
    # reste en transition. Lecture impossible = transition : ce contrôle ne doit
    # jamais empêcher une création.
    jeton_exige = False
    gabarit = None
    if body.boot_mode in ("template", "cloudinit") and body.template_id:
        try:
            modeles = _annoter_gabarits(await _provider(h).list_all_templates(h))
            gabarit = next((m for m in modeles if str(m.get("vmid")) == str(body.template_id)), None)
            jeton_exige = bool(gabarit and gabarit.get("osiris")
                               and gabarit["osiris"].get("etat") == "a_jour")
        except Exception:
            _hv_log.warning("État du gabarit %s illisible : VM en mode transition", body.template_id)
    _decouper_en_lvm(body, gabarit)
    user_data = ""
    if body.boot_mode == "cloudinit":
        user_data = _render_cloud_init_user_data(h, body, mac_plain, jeton_clair)

    # ── Fiche + audit AVANT le moindre appel à l'hyperviseur ───────────────────
    # Ils étaient écrits après le démarrage de la VM. Tout ce qui interrompait la
    # requête entre les deux laissait une VM qui tourne sans AUCUNE trace : ni
    # dans l'inventaire, ni dans l'audit — donc invisible et non redéployable.
    # Pas seulement une erreur de base : surtout l'annulation de la requête quand
    # le client raccroche pendant un clone qui dure des minutes (`CancelledError`
    # n'est même pas une `Exception`, aucun `except` métier ne la rattrape).
    # C'est ce qui est arrivé à la VM 101 le 2026-07-29 à 16:31.
    # En inversant l'ordre, le pire résidu devient une fiche sans VM : visible
    # dans l'UI et supprimable en un clic. On préfère nettement cette erreur-là.
    try:
        with Session(engine) as session:
            machine = Machine(
                mac=mac_plain,
                hostname=body.hostname,
                client=body.client,
                os=body.os,
                ou=body.ou,
                status="pending",
                profile_id=body.profile_id,
                organization_id=body.organization_id,
                supervised=_vm_supervisee(body),
                hypervisor_id=hv_id,
                proxmox_vm_id=vm_id,
                proxmox_node=body.node,
                vm_bridge=body.bridge,
                disques=(json.dumps([d.model_dump() for d in body.disques])
                         if body.os != "windows" else ""),
                compte=json.dumps(body.compte.model_dump()) if body.compte else "",
                root_gb=body.root_gb if body._lvm else None,
                swap_gb=body.swap_gb if body._lvm else None,
                jeton_hash=jeton_hash,
                jeton_exige=jeton_exige,
                ip_cidr=body.ip_cidr.strip(),
                gateway=body.gateway.strip(),
                dns_servers=body.dns_servers.strip(),
                # Conserve sur la fiche : le script doit rester disponible pour un
                # redeploiement ou une relance de /firstboot-*, longtemps apres que
                # la requete de creation a disparu.
                post_script=body.post_script or "",
            )
            session.add(machine)
            _log(session, current_user, "create_vm", target_mac=mac_plain, details={
                "hostname": body.hostname, "vm_id": vm_id, "boot_mode": body.boot_mode,
                "node": body.node, "hypervisor_id": hv_id,
            })
            session.commit()
            session.refresh(machine)
    except Exception as exc:
        # L'index unique partiel (hypervisor_id, proxmox_vm_id) fait echouer ICI un
        # second deploiement qui aurait recu le meme numero de `nextid` — donc AVANT
        # le moindre appel a l'hyperviseur. C'est la reservation qui manquait : deux
        # creations simultanees se voyaient attribuer le meme identifiant, la
        # premiere creait la VM, et le rollback de la seconde la purgeait.
        if _est_conflit_de_reservation(exc):
            raise HTTPException(status_code=409,
                                detail=await _explication_reservation(h, vm_id))
        raise HTTPException(
            status_code=500,
            detail=f"Impossible d'enregistrer la machine dans OSIRIS ({exc}) — "
                   f"aucune VM n'a été créée sur l'hyperviseur.",
        )

    try:
        created = await provider.provision_vm(
            h, body, vm_id, mac_colons, mac_plain, user_data,
            lambda mac: _render_cloud_init_user_data(h, body, mac, jeton_clair),
            jeton=jeton_clair,
        )
        if created:
            # vSphere décide de l'identifiant ET de la MAC au moment du clone.
            # La fiche existe déjà (écrite avant tout appel à l'hyperviseur) :
            # on la corrige avec ce que la plateforme a réellement attribué,
            # sans quoi la machine s'annoncerait sous une MAC inconnue d'OSIRIS.
            vm_id = created.get("vm_id") or vm_id
            real_mac = created.get("mac") or mac_plain
            # L'UUID que l'hyperviseur vient de generer : c'est desormais L'ANCRE
            # d'identite de cette VM. Toute action ulterieure la comparera, ce qui
            # rend impossible d'agir sur une VM ayant herite du meme numero.
            vm_uuid = created.get("vm_uuid") or ""
            with Session(engine) as session:
                m = session.exec(select(Machine).where(Machine.mac == mac_plain)).first()
                if m:
                    m.proxmox_vm_id = vm_id
                    if vm_uuid:
                        m.vm_uuid = vm_uuid
                    if real_mac != mac_plain:
                        m.mac = real_mac
                        _log(session, current_user, "update_machine", target_mac=real_mac,
                             details={"mac_provisoire": mac_plain,
                                      "mac_attribuee_par_hyperviseur": real_mac})
                    session.add(m)
                    session.commit()
            mac_plain = real_mac
            if not vm_uuid:
                _hv_log.warning(
                    "VM %s creee sans UUID lisible : les verifications d'identite "
                    "retomberont sur son nom (« %s »)", vm_id, body.hostname)
    except Exception as exc:
        # Échec côté hyperviseur : on détruit ce qui a pu être créé et on retire
        # la fiche, mais la ligne d'audit `create_vm_failed` reste.
        #
        # Sauf si le numéro était déjà pris : là, rien n'a été créé, et « nettoyer »
        # voudrait dire détruire la VM du tiers. On retire seulement la fiche.
        #
        # `nom_attendu` est la seconde couche : ce nettoyage ne doit toucher QUE la
        # VM de ce déploiement. L'échec le plus banal ici est « VM déjà existante »,
        # et détruire sur ce seul numéro purgeait alors la VM d'un tiers.
        if not isinstance(exc, IdentifiantVmOccupe):
            await provider.destroy_vm(h, body.node, vm_id, nom_attendu=body.hostname)
        _rollback_vm_machine(current_user, body, hv_id, vm_id, mac_plain, exc)
        raise

    # Premiere ligne du journal, ecrite APRES la bascule de MAC : sur vSphere,
    # c'est l'hyperviseur qui attribue l'adresse materielle au moment du clone,
    # et le journal est indexe dessus. L'ecrire avant la rattacherait a la MAC
    # provisoire, donc a personne.
    #
    # Sans elle, une VM qui ne rappelle jamais laisse un journal VIDE — c'est
    # exactement ce qu'on a lu le 25/08 : ni erreur, ni ligne, rien a montrer a
    # l'operateur. Une seule ligne suffit a transformer « aucune trace » en
    # « creee a telle heure, puis plus rien », qui se diagnostique.
    try:
        with Session(engine) as session:
            _append_log_line(
                session, mac_plain, _current_run(session, mac_plain),
                _stamp(f"VM {vm_id} creee sur « {h.name} » ({body.node}) en mode "
                       f"{body.boot_mode} — en attente du premier rappel de la machine"))
            session.commit()
    except Exception:
        # Le journal est un confort de diagnostic : son echec ne doit pas faire
        # rendre une erreur pour une VM qui, elle, a bien ete creee.
        _hv_log.warning("VM %s creee, mais la premiere ligne de journal n'a pas "
                        "pu etre ecrite", vm_id)

    return {
        "mac": mac_plain,
        "vm_id": vm_id,
        "node": body.node,
        "hostname": body.hostname,
        "boot_mode": body.boot_mode,
        "status": "pending",
    }


async def _agrandir_disque_si_besoin(h: Hypervisor, node: str, vm_id: int,
                                     disque: str, taille_gb: int) -> None:
    """
    Agrandit `disque` à `taille_gb` Go, mais UNIQUEMENT s'il est plus petit.

    Un clone hérite de la taille du template. Proxmox refuse de rétrécir un disque
    (« can't shrink disk »), et un resize à taille égale échoue aussi ; sans ce
    garde-fou, cloner à la taille du template ferait planter le déploiement.
    """
    if not taille_gb:
        return
    cfg = await _proxmox_get(h, f"/api2/json/nodes/{node}/qemu/{vm_id}/config")
    m = re.search(r"size=(\d+)([GMT])", str(cfg.get(disque, "")))
    actuel_gb = 0
    if m:
        n, unite = int(m.group(1)), m.group(2)
        actuel_gb = n * 1024 if unite == "T" else n // 1024 if unite == "M" else n
    if taille_gb > actuel_gb:
        await _proxmox_request(h, "PUT", f"/api2/json/nodes/{node}/qemu/{vm_id}/resize",
                               {"disk": disque, "size": f"{taille_gb}G"})


async def _explication_reservation(h: Hypervisor, vm_id: int) -> str:
    """
    Dire QUELLE fiche retient ce numéro, et si sa VM existe encore.

    Le message d'origine accusait « un déploiement simultané ». C'est une cause
    possible, mais rarement la vraie : le cas courant est une VM supprimée dans
    l'interface de l'hyperviseur sans que sa fiche OSIRIS ait été retirée.
    `nextid` repropose alors le numéro, la réservation le refuse, et l'opérateur
    lit une explication qui ne correspond pas à ce qu'il vient de faire.

    OSIRIS ne retire PAS la fiche de lui-même : elle porte un historique de
    déploiement, et supprimer un enregistrement sur la seule foi d'une VM absente
    serait exactement le raisonnement qu'on s'interdit partout ailleurs. On nomme
    la fiche, on dit ce qu'on a constaté, l'opérateur tranche.
    """
    with Session(engine) as session:
        autre = session.exec(select(Machine).where(
            Machine.hypervisor_id == h.id,
            Machine.proxmox_vm_id == vm_id)).first()
        nom = autre.hostname if autre else ""
        mac = autre.mac if autre else ""
        node = autre.proxmox_node if autre else ""

    if not nom:
        return (f"L'identifiant de VM {vm_id} est déjà réservé sur cet hyperviseur. "
                f"Relancer la création : aucune VM n'a été créée ni modifiée.")

    if node and await _config_vm(h, node, vm_id) is None:
        return (f"L'identifiant {vm_id} est retenu par la fiche « {nom} » ({mac}), "
                f"mais cette VM n'existe plus sur l'hyperviseur — elle a été supprimée "
                f"en dehors d'OSIRIS. Retirer la fiche dans Machines, puis relancer. "
                f"Aucune VM n'a été créée ni modifiée.")

    return (f"L'identifiant {vm_id} est déjà utilisé par la fiche « {nom} » ({mac}), "
            f"dont la VM existe toujours — déploiement simultané, ou numéro réattribué. "
            f"Relancer la création : aucune VM n'a été créée ni modifiée.")


def _est_conflit_de_reservation(exc: Exception) -> bool:
    """L'écriture a-t-elle buté sur l'index de réservation (hypervisor_id, proxmox_vm_id) ?

    On lit `exc.orig`, le message du pilote, et NON `str(exc)` : ce dernier y
    ajoute l'ordre SQL complet, où « proxmox_vm_id » figure comme simple nom de
    colonne. Une banale collision de MAC passait alors pour un conflit de
    réservation, avec un message qui désignait la mauvaise cause.

    Postgres nomme l'index dans son message, SQLite nomme les colonnes : on
    accepte les deux formes.
    """
    origine = str(getattr(exc, "orig", "") or "")
    return ("ix_machine_vm_reservation" in origine
            or ("proxmox_vm_id" in origine and "hypervisor_id" in origine))


def _pool_clone(h: Hypervisor) -> dict:
    """`{"pool": …}` si l'hyperviseur en déclare un, `{}` sinon.

    Ranger les VM d'OSIRIS dans un pool Proxmox est ce qui permet de n'attribuer
    au jeton que des droits sur `/pool/<pool>` au lieu de `/`. À partir de là, ce
    n'est plus le code qui garantit qu'OSIRIS ne touche pas aux autres VM : c'est
    l'hyperviseur qui le REFUSE. Sans pool, le comportement est inchangé.
    """
    pool = (getattr(h, "pool", "") or "").strip()
    return {"pool": pool} if pool else {}


def _ajouter_pool(h: Hypervisor, config: dict) -> None:
    """Ajoute le pool à une configuration de création de VM, s'il y en a un."""
    config.update(_pool_clone(h))


class IdentifiantVmOccupe(HTTPException):
    """Le numéro visé appartenait déjà à une VM : rien n'a été créé, rien à nettoyer.

    Type distinct et non simple 409 : le chemin d'erreur de `create_vm` enchaîne sur
    la destruction de « ce qui a pu être créé », ce qui n'a aucun sens ici — et
    viserait la VM du tiers. Le contrôle de nom de `_destroy_vm_quietly` l'arrêterait
    aussi, mais faire reposer la sécurité d'une purge sur une seule couche est un
    pari qu'on ne prend pas.
    """


async def _cloner_template(h: Hypervisor, body, vm_id: int) -> None:
    """
    Clone un template vers le nœud demandé, où que vive le template.

    Dans un cluster Proxmox, une VM a deux moitiés qui ne vivent pas au même
    endroit : sa CONFIGURATION appartient à un nœud précis, son DISQUE est sur le
    stockage. Sur un stockage partagé, le disque est lisible par tous les nœuds —
    seul le fichier de configuration est ancré quelque part.

    L'appel de clonage doit donc être adressé au nœud qui détient la
    configuration du template, faute de quoi Proxmox répond que la VM n'existe
    pas chez lui. On y ajoute `target` pour dire où la VM doit naître.

    Sans ça, une VM naissait toujours sur le nœud de son modèle : un template
    posé sur un nœud condamnait tous ses déploiements à ce nœud, alors que le
    cluster en compte quatre et que le disque est accessible partout.
    """
    source = await _noeud_du_template(h, body.template_id)
    params = {
        **_pool_clone(h),
        "newid":   vm_id,
        "name":    body.hostname,
        "full":    1,            # clone complet (indépendant du template)
        "storage": body.storage,
    }
    # `target` seulement s'il change quelque chose : le passer inutilement ferait
    # échouer un cluster à un seul nœud, ou un template sur stockage local.
    if source != body.node:
        params["target"] = body.node

    try:
        upid = await _proxmox_post(
            h, f"/api2/json/nodes/{source}/qemu/{body.template_id}/clone", params)
    except HTTPException as e:
        if source != body.node and "shared" in str(e.detail).lower():
            raise HTTPException(status_code=400, detail=(
                f"Le template {body.template_id} vit sur le nœud « {source} » et son "
                f"disque n'est pas sur un stockage partagé : il ne peut pas être cloné "
                f"vers « {body.node} ». Déployer sur « {source} », ou déplacer le disque "
                f"du template sur un stockage partagé. Détail : {e.detail}"))
        raise
    # La tâche appartient au nœud qui l'a LANCÉE, c'est-à-dire `source` — pas au
    # nœud d'accueil. Un UPID interrogé ailleurs se fait répondre « no such task »,
    # et le déploiement échoue alors que le clone, lui, se déroule très bien.
    await _proxmox_wait_task(h, source, str(upid), max_wait=600)


async def _noeud_du_template(h: Hypervisor, template_id: int) -> str:
    """Nœud qui détient la configuration d'un template, cherché dans tout le cluster."""
    for v in await _proxmox_get(h, "/api2/json/cluster/resources?type=vm") or []:
        if int(v.get("vmid", 0)) == int(template_id):
            return str(v.get("node", ""))
    raise HTTPException(status_code=404, detail=(
        f"Template {template_id} introuvable sur cet hyperviseur — il a peut-être été "
        f"supprimé depuis que le formulaire a été ouvert."))


async def _verifier_identifiant_libre(h: Hypervisor, node: str, vm_id: int) -> None:
    """
    Refuse de provisionner sur un identifiant DÉJÀ OCCUPÉ, avant toute écriture.

    `cluster/nextid` ne réserve rien : il constate. Entre sa réponse et la création,
    n'importe qui peut prendre le numéro depuis l'interface Proxmox. Laisser
    l'hyperviseur répondre « already exists » suffisait à interrompre le
    déploiement, mais l'échec partait ensuite dans le chemin de nettoyage — donc
    vers la destruction de la VM du tiers. On coupe en amont, avec un message qui
    nomme la vraie cause.
    """
    cfg = await _config_vm(h, node, vm_id)
    if cfg is None:
        return
    nom = str(cfg.get("name", "")).strip() or "(sans nom)"
    raise IdentifiantVmOccupe(status_code=409, detail=(
        f"L'identifiant {vm_id} est déjà occupé sur le nœud « {node} » par la VM "
        f"« {nom} » — elle a été créée entre l'attribution du numéro et maintenant. "
        f"Relancer la création : cette VM n'a été ni modifiée, ni détruite."))


async def _provision_vm(h: Hypervisor, body, vm_id: int, mac_colons: str,
                        mac_plain: str, user_data: str = "", jeton: str = "") -> None:
    """Crée et démarre la VM côté Proxmox (PXE : VM vierge ; cloud-init : clone de template)."""
    import urllib.parse

    # Avant la moindre écriture : ce numéro est-il vraiment libre ?
    await _verifier_identifiant_libre(h, body.node, vm_id)

    if body.boot_mode == "pxe":
        # ── Chemin PXE ──────────────────────────────────────────────────────────
        # Le format des disques dépend du stockage : Lab_CEPH (RBD) refuse le qcow2.
        storages = await _proxmox_get(h, f"/api2/json/nodes/{body.node}/storage")
        fmt = _suffixe_format(storages, body.storage)
        if body.os == "windows":
            # VM Windows : matériel compatible pilotes *inbox* (aucune injection virtio).
            #  - SATA (sata0) + NIC e1000  => WinPE voit disque et réseau sans driver.
            #  - OVMF/q35 + efidisk0       => le déploiement WinPE fait du GPT/UEFI
            #    (bcdboot /f UEFI) : le firmware DOIT être UEFI, pas SeaBIOS.
            #  - SecureBoot désactivé (pre-enrolled-keys=0) pour ne pas bloquer WinPE.
            #    TPM non nécessaire : DISM applique le WIM sans passer par setup.exe.
            #
            # WinPE est livré en CD-ROM, PAS en PXE : l'OVMF de Proxmox n'expose
            # aucune entrée de boot réseau (vérifié en e1000 comme en virtio) et la
            # chaîne iPXE+wimboot n'a jamais rendu la main. Le même boot.wim de
            # 635 Mo démarre sans broncher depuis un CD (validé le 2026-08-05).
            iso_volid = body.iso or await _ensure_winpe_iso(h, body.node, storages)
            vm_config: dict = {
                "vmid": vm_id, "name": body.hostname,
                "cores": body.vcpus, "sockets": 1, "memory": body.ram_mb,
                "net0": f"e1000={mac_colons},bridge={body.bridge}",
                "ostype": body.win_ostype or "win11",
                "bios": "ovmf", "machine": "q35",
                # Sans `cpu`, l'API Proxmox retombe sur `kvm64`, qui n'expose ni
                # POPCNT ni SSE4.2 — or Windows Server 2025 et Windows 11 24H2 les
                # EXIGENT, WinPE compris. Le symptôme est trompeur : le boot.wim se
                # charge entièrement en mémoire (~940 Mo), puis la machine meurt
                # sans un octet émis sur le réseau. Constaté le 2026-08-05.
                # `x86-64-v2-AES` plutôt que `host` : mêmes instructions requises,
                # mais la VM reste migrable entre des nœuds hétérogènes.
                "cpu": "x86-64-v2-AES",
                "efidisk0": f"{body.storage}:1,efitype=4m,pre-enrolled-keys=0{fmt}",
                "agent": "enabled=1", "onboot": 1,
                "ide2": f"{iso_volid},media=cdrom",
                # Le CD d'abord : la VM naît pour être déployée. C'est
                # `_orienter_boot_vm_windows` qui la renvoie sur son disque quand
                # WinPE annonce la fin, et qui la ramène sur le CD au redéploiement.
                # Mettre le disque en premier « pour éviter la boucle » semblait plus
                # simple — le firmware finit par retomber sur le CD — mais coûtait
                # ~170 s d'expiration à chaque déploiement ET rendait tout
                # redéploiement impossible, le disque installé gardant la main.
                "boot": "order=ide2;sata0",
                "sata0": f"{body.storage}:{body.disk_gb}{fmt}",
            }
        else:
            vm_config = {
                "vmid": vm_id, "name": body.hostname,
                "cores": body.vcpus, "sockets": 1, "memory": body.ram_mb,
                "net0": f"virtio={mac_colons},bridge={body.bridge}",
                "ostype": "l26", "agent": "enabled=1", "onboot": 1,
                "boot": "order=net0;scsi0;ide2",
                "scsihw": "virtio-scsi-pci",
                "scsi0": f"{body.storage}:{body.disk_gb}{fmt}",
            }
        # Disques supplémentaires, laissés VIERGES : c'est le premier démarrage
        # qui les formate et les monte. Sur le matériel Windows (SATA), le disque
        # de données unique prend la place suivante sur le même contrôleur.
        if body.os == "windows":
            if body.data_disk_gb:
                vm_config["sata1"] = f"{body.storage}:{body.data_disk_gb}{fmt}"
        else:
            vm_config.update(config_proxmox(disques_hyperviseur(body), body.storage, "scsi", fmt))
        if body.iso and "ide2" not in vm_config:
            vm_config["ide2"] = f"{body.iso},media=cdrom"
        vm_config["smbios1"] = _smbios_avec_jeton(None, jeton)
        _ajouter_pool(h, vm_config)
        # La création est une TÂCHE Proxmox, et l'ajout au pool en fait partie.
        # Démarrer sans l'attendre, c'est démarrer une VM qui n'est pas encore dans
        # le pool — or le jeton n'a de droits QUE par le pool : 403 VM.PowerMgmt,
        # VM laissée sans fiche (vu le 09/10 sur Site-C). Les clones attendaient déjà.
        upid = await _proxmox_post(h, f"/api2/json/nodes/{body.node}/qemu", vm_config)
        if isinstance(upid, str):
            await _proxmox_wait_task(h, body.node, upid)
        await _proxmox_post(h, f"/api2/json/nodes/{body.node}/qemu/{vm_id}/status/start")

    elif body.boot_mode == "template":
        # ── Chemin template : clone nu (Windows sysprepé ou Linux) ────────────────
        # Ni user-data, ni snippet : le clone porte déjà tout ce qu'il faut (agent
        # d'amorçage cuit dans le template). Il lit sa propre MAC au premier
        # démarrage et rappelle OSIRIS, qui lui sert son script. Le lecteur
        # cloud-init du gabarit, s'il en a un, reste : c'est lui qui adapte le
        # réseau de l'image à la nouvelle carte (cf. plus bas).
        await _cloner_template(h, body, vm_id)

        # Matériel selon l'OS, comme à la création PXE : Windows en SATA + e1000
        # (pilotes inbox), Linux en virtio. La MAC est OBLIGATOIREMENT neuve — sinon
        # le clone hérite de celle du template et deux VM se disputent le réseau.
        if body.os == "windows":
            disque = "sata0"
            cfg = {"net0": f"e1000={mac_colons},bridge={body.bridge}", "boot": "order=sata0"}
        else:
            disque = "scsi0"
            cfg = {"net0": f"virtio={mac_colons},bridge={body.bridge}", "boot": "order=scsi0"}
        cfg.update({"cores": body.vcpus, "memory": body.ram_mb,
                    "agent": "enabled=1", "onboot": 1})
        # Disques vierges : formatés et montés au premier démarrage.
        if body.os == "windows":
            if body.data_disk_gb:
                cfg["sata1"] = f"{body.storage}:{body.data_disk_gb}"
        else:
            cfg.update(config_proxmox(disques_hyperviseur(body), body.storage))
        # Le jeton, par le seul canal que l'invité lit sans réseau ; l'UUID du clone
        # est conservé, le numéro de série du gabarit écrasé.
        cfg["smbios1"] = _smbios_avec_jeton(
            await _proxmox_get(h, f"/api2/json/nodes/{body.node}/qemu/{vm_id}/config"), jeton)
        await _proxmox_put(h, f"/api2/json/nodes/{body.node}/qemu/{vm_id}/config", cfg)

        # Un template fabriqué depuis un déploiement PXE traîne le lecteur CD WinPE
        # (ide2). Inutile sur un clone sysprepé — il ne s'en sert pas (boot disque) —
        # et il garde une référence vers une ISO qui peut être supprimée ou mise à
        # jour. On l'ôte quand il est là.
        conf = await _proxmox_get(h, f"/api2/json/nodes/{body.node}/qemu/{vm_id}/config")
        # Seulement un vrai CD (ISO). Le LECTEUR CLOUD-INIT d'un gabarit Linux est
        # lui aussi « media=cdrom », et il emportait tout avec lui : sans lui,
        # cloud-init se désactive, et la configuration réseau de l'image — qui
        # vise la carte de la VM de CONSTRUCTION par son adresse MAC — ne
        # correspond plus à rien. Le clone démarrait carte éteinte, sans jamais
        # demander d'adresse (vu le 07/10 sur Site-C, gabarit Ubuntu 9006).
        ide2 = str(conf.get("ide2", ""))
        a_retirer = ["ide2"] if "cdrom" in ide2 and "cloudinit" not in ide2 else []
        # Le mot de passe cloud-init du gabarit : jamais hérité (cf. chemin cloud-init)
        if conf.get("cipassword"):
            a_retirer.append("cipassword")
        if a_retirer:
            await _proxmox_put(h, f"/api2/json/nodes/{body.node}/qemu/{vm_id}/config",
                               {"delete": ",".join(a_retirer)})

        # Le disque système hérite de la taille du template. On ne l'agrandit que s'il
        # est demandé PLUS grand : Proxmox refuse de rétrécir, et un resize à taille
        # égale est une erreur inutile. (L'extension de la partition côté invité reste
        # à la charge du premier démarrage / de l'admin — ici on n'ajoute que l'espace.)
        await _agrandir_disque_si_besoin(h, body.node, vm_id, disque, body.disk_gb)

        await _proxmox_post(h, f"/api2/json/nodes/{body.node}/qemu/{vm_id}/status/start")

    else:
        # ── Chemin cloud-init (clone de template) ────────────────────────────────
        await _cloner_template(h, body, vm_id)

        # Le clone EXISTE desormais sur l'hyperviseur. Toute erreur au-dela doit le
        # detruire : sinon on laisse une VM fantome et ses volumes derriere soi, et
        # `nextid` reattribue le meme identifiant a la tentative suivante — qui
        # echoue alors sur « disk already exists ». Constate 3 fois le 2026-07-29.
        # La destruction est faite par l'appelant, qui couvre AUSSI l'echec du
        # clone lui-meme et retire la fiche au passage.
        # Le user-data est rendu par l'appelant (commun aux deux hyperviseurs).
        # Le profil reste nécessaire ici pour le repli sans snippets.
        profile_tpl = _profile_for_template(_resolve_profile_for_vm(body))

        # Configurer le clone : MAC, cloud-init drive, redimensionner le disque
        cloud_config: dict = {
            "net0":   f"virtio={mac_colons},bridge={body.bridge}",
            "cores":  body.vcpus,
            "memory": body.ram_mb,
            "agent":  "enabled=1",
            "onboot": 1,
            "boot":   "order=scsi0",
        }
        # Le lecteur cloud-init n'est ajoute QUE s'il manque. Un template qui a deja
        # le sien voit son image recopiee par le clone ; en redemander une au meme nom
        # fait echouer Proxmox sur « rbd create 'vm-<id>-cloudinit' : File exists »,
        # et le clone est detruit dans la foulee. Un template porte son lecteur des
        # qu'il a ete regenere une fois (un simple `qm set --ipconfig0` materialise
        # l'image), donc supposer qu'il n'en a pas ne tient pas.
        conf_clone = await _proxmox_get(h, f"/api2/json/nodes/{body.node}/qemu/{vm_id}/config")
        if not _a_un_lecteur_cloudinit(conf_clone):
            cloud_config["ide2"] = f"{body.storage}:cloudinit"
        # Le jeton en numéro de série SMBIOS (cf. `_smbios_avec_jeton`) : le
        # cloud-init de Proxmox n'arrive pas dans la VM, ce canal-là si.
        cloud_config["smbios1"] = _smbios_avec_jeton(conf_clone, jeton)
        # Le mot de passe cloud-init du GABARIT, recopié par le clone : cloud-init le
        # poserait sur le compte du profil (`ciuser` ci-dessous), donc le même mot
        # de passe sur toutes les VM du gabarit. Vu le 07/10 sur le 9003 de Site-B et
        # de Site-C, resté de sa construction. Un compte d'administration n'a que des
        # clés ; l'accès console de secours, c'est le mot de passe root par machine.
        if conf_clone.get("cipassword"):
            cloud_config["delete"] = "cipassword"

        # Le template n'a qu'un disque : ceux-ci s'ajoutent, vierges, et seront
        # formatés puis montés au premier démarrage (aucun sur un gabarit LVM).
        cloud_config.update(config_proxmox(disques_hyperviseur(body), body.storage))

        # Adressage : cloud-init applique `ipconfig0` au premier demarrage.
        # Sans lui, Proxmox laisse la carte en DHCP.
        if body.ip_cidr:
            ipconfig = f"ip={body.ip_cidr}"
            if body.gateway:
                ipconfig += f",gw={body.gateway}"
            cloud_config["ipconfig0"] = ipconfig
            if body.dns_servers:
                cloud_config["nameserver"] = body.dns_servers.replace(",", " ")
        else:
            cloud_config["ipconfig0"] = "ip=dhcp"

        if h.snippets_storage:
            snippet_name = f"osiris-{vm_id}-user-data.yaml"
            await _proxmox_upload_snippet(h, body.node, h.snippets_storage, snippet_name, user_data)
            cloud_config["cicustom"] = f"user={h.snippets_storage}:snippets/{snippet_name}"
        else:
            # Fallback : paramètres cloud-init basiques sans cicustom
            cloud_config["ciuser"] = profile_tpl.get("default_user", "osiris")
            ssh_keys = profile_tpl.get("ssh_authorized_keys", "")
            if ssh_keys:
                cloud_config["sshkeys"] = urllib.parse.quote(ssh_keys.strip(), safe="")

        await _proxmox_put(h, f"/api2/json/nodes/{body.node}/qemu/{vm_id}/config", cloud_config)

        # Redimensionner le disque si nécessaire.
        # ⚠️ resize est un PUT, PAS un POST : en POST, Proxmox répond
        # « Method not implemented » (501) et toute création cloud-init échoue.
        await _proxmox_request(h, "PUT", f"/api2/json/nodes/{body.node}/qemu/{vm_id}/resize", {
            "disk": "scsi0", "size": f"{body.disk_gb}G",
        })

        await _proxmox_post(h, f"/api2/json/nodes/{body.node}/qemu/{vm_id}/status/start")



@app.websocket("/ws/machines")
async def ws_machines(websocket: WebSocket):
    if not await manager.connect(websocket):
        return
    try:
        while True:
            await websocket.receive_text()  # maintient la connexion ouverte
    except WebSocketDisconnect:
        manager.disconnect(websocket)
