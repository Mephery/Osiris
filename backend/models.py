# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
import os
import re
import urllib.parse
from datetime import datetime, timezone
from typing import Optional
from dotenv import load_dotenv
from sqlalchemy import Index, text
from sqlmodel import Field, SQLModel, create_engine, Session


def normalize_model(name: str) -> str:
    """'OptiPlex 7090' → 'optiplex7090' — clé de recherche insensible à la casse/espaces."""
    return re.sub(r'[^a-z0-9]', '', name.lower())

load_dotenv()


class Organization(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str                          # "Acme Corp"
    slug: str = Field(unique=True)     # "acme-corp"  — utilisé dans les URLs plus tard
    webhook_url: str = Field(default="")   # URL webhook (Teams, Slack, Discord…)
    # Adresse du serveur/proxy Zabbix qui collecte les machines de cette organisation
    # (ex. "192.0.2.130"). Les agents sont configurés en mode ACTIF : ils sortent
    # vers cette adresse en TCP 10051, le collecteur n'a jamais à les joindre.
    # Vide = pas de supervision pour cette organisation.
    zabbix_server: str = Field(default="")
    # Mot de passe administrateur BIOS pose sur les machines de cette organisation,
    # chiffre Fernet comme DomainConfig.join_password. Vide = on ne touche pas au BIOS.
    bios_password: str = Field(default="")
    # Prefixe des 4 premiers octets de la MAC imposee par le client, en hexa sans
    # separateur (ex. "02aabbcc"). Les 2 derniers octets sont derives des 3 derniers
    # chiffres du hostname. Vide = on ne reecrit pas la MAC. Voir _mac_from_hostname().
    mac_prefix: str = Field(default="")
    # Licence WithSecure du client : cle d'abonnement (chiffree Fernet) et identifiant
    # de profil WithSecure. L'application WithSecure ne porte que des marqueurs,
    # remplaces au deploiement par ces valeurs. Vide = WithSecure refuse pour les
    # machines de cette organisation, jamais de repli sur une autre licence.
    # Voir licences.py.
    withsecure_voucher: str = Field(default="")
    withsecure_profile_id: str = Field(default="")
    # ID d'affectation TeamViewer du client (chiffre Fernet) : le poste s'inscrit
    # seul dans le compte TeamViewer, dans le groupe choisi par la configuration de
    # cet ID, sans mot de passe. Vide = repli sur le mot de passe du profil
    # (nom + suffixe) s'il en a un. Migration 0052.
    teamviewer_assignment: str = Field(default="")
    # Etiquette GLPI du client (ex. « pleiade ») : envoyee par l'agent GLPI avec
    # chaque inventaire ; la regle d'affectation de GLPI range la machine dans
    # l'entite qui porte la meme etiquette. Pas un secret. Vide = la machine
    # tombe dans l'entite par defaut (dit dans le journal). Migration 0054.
    glpi_tag: str = Field(default="")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class User(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(unique=True, index=True)
    hashed_password: str
    role: str = Field(default="technician")   # "admin" ou "technician"
    totp_secret: str = Field(default="")      # secret TOTP chiffre Fernet - vide = 2FA desactive
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ApiKey(SQLModel, table=True):
    __tablename__ = "api_key"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    name: str                              # label choisi par l'utilisateur
    prefix: str = Field(index=True)        # 16 premiers caracteres de la cle (pour lookup rapide)
    key_hash: str                          # SHA-256 de la cle complete
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_used_at: Optional[datetime] = Field(default=None)


class DomainConfig(SQLModel, table=True):
    __tablename__ = "domain_config"

    id: Optional[int] = Field(default=None, primary_key=True)
    organization_id: int = Field(foreign_key="organization.id", index=True)
    name: str                              # label affiche dans l'UI, ex: "Siege principal"
    domain: str                            # "corp.example.local"
    join_user: str = Field(default="")    # compte de jonction (clair)
    join_password: str = Field(default="")  # chiffre Fernet
    default_ou: str = Field(default="")   # OU par defaut pour les machines
    wifi_ssid: str = Field(default="")    # SSID WiFi pousse aux machines qui joignent ce domaine
    wifi_password: str = Field(default="")  # mot de passe WiFi chiffre Fernet
    # Groupe AD qui recoit sudo (AVEC mot de passe) sur les postes Linux joints.
    # Vide = aucun compte du domaine n'a sudo.
    linux_sudo_group: str = Field(default="")
    # Groupe AD qui a acces a Docker sur les postes Linux (le socket lui
    # appartient). Acces a Docker = root sur la machine : derogation declaree.
    linux_docker_group: str = Field(default="")


class VpnTunnel(SQLModel, table=True):
    __tablename__ = "vpn_tunnel"

    id: Optional[int] = Field(default=None, primary_key=True)
    organization_id: int = Field(foreign_key="organization.id", index=True, unique=True)
    name: str                              # label affiche dans l'UI, ex: "Tunnel Acme"
    slug: str = Field(unique=True)         # nom de fichier / instance systemd, ex: "acme"
    ovpn_config: str = Field(default="")   # contenu du .ovpn chiffre Fernet
    remote_dns: str = Field(default="")    # IP(s) du DNS interne du client, separees par des virgules
    route_cidr: str = Field(default="")    # reseau du client joignable via le tunnel, ex: "10.8.0.0/16"
    vpn_username: str = Field(default="")  # compte auth-user-pass cote client (clair, comme DomainConfig.join_user)
    vpn_password: str = Field(default="")  # mot de passe auth-user-pass, chiffre Fernet
    requires_totp: bool = Field(default=False)  # si True, un code TOTP saisi par un humain est requis a chaque Apply (jamais stocke)
    enabled: bool = Field(default=True)
    status: str = Field(default="unknown")            # unknown | active | inactive | failed
    last_applied_at: Optional[datetime] = Field(default=None)
    # Session ouverte A DUREE LIMITEE : le tunnel porte le compte d'une personne sur le
    # pare-feu du client, il ne doit pas rester connecte en dehors des deploiements.
    # Ferme a `expires_at` (minuterie systemd, meme API arretee) ou apres un temps sans
    # activite de deploiement de l'organisation (cf. vpn.raison_de_fermer).
    expires_at: Optional[datetime] = Field(default=None)
    closed_at: Optional[datetime] = Field(default=None)
    close_reason: str = Field(default="")             # "" | expiree | inactif | manuel | hors_osiris
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Profile(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    os: str                                          # "ubuntu" ou "windows"
    locale: str   = Field(default="fr_FR.UTF-8")    # ex. en_US.UTF-8 pour Ubuntu, fr-FR pour Windows
    keyboard: str = Field(default="fr")
    timezone: str = Field(default="Europe/Paris")
    default_user: str  = Field(default="osiris")    # Ubuntu : nom de l'utilisateur local créé
    extra_packages: str = Field(default="")         # Ubuntu : paquets séparés par virgule
    join_domain: bool  = Field(default=False)       # Windows : joindre l'AD (jamais par défaut : sans compte, le déploiement échoue)
    domain: str = Field(default="")                 # Windows : domaine AD
    domain_join_user: str = Field(default="")       # Compte de jonction AD (ex: svc-joinpc)
    domain_join_password: str = Field(default="")   # Mot de passe chiffré Fernet
    win_image: str = Field(default="")              # Golden image : nom du .wim sur le partage (vide = install.wim auto)
    win_index: int = Field(default=1)               # Index de l'édition Windows dans le WIM (1=Home, 6=Pro typiquement)
    enable_bitlocker: bool = Field(default=True)    # Activer BitLocker au premier demarrage Windows
    bitlocker_pin: bool = Field(default=False)      # True = TPM+PIN (PIN demande a chaque demarrage), False = TPM seul
    network_drives: str = Field(default="")         # JSON : [{"letter":"Z","path":"\\\\srv\\share"}]
    printers: str = Field(default="")              # JSON : ["\\\\srv\\imprimante1"]
    post_script: str = Field(default="")
    domain_config_id: Optional[int] = Field(default=None, foreign_key="domain_config.id")  # si set, prend le dessus sur les champs domain/join_* inline
    tv_suffix: str = Field(default="")              # Suffixe TeamViewer chiffré Fernet
    app_ids: str   = Field(default="")              # IDs d'apps séparés par virgule : "1,3,7"
    laps_rotation_days: int = Field(default=0)      # 0 = rotation desactivee
    machine_type: str = Field(default="workstation")       # "workstation" | "server"
    ssh_authorized_keys: str = Field(default="")           # clés SSH (une par ligne)
    # Serveurs de temps, séparés par des virgules. Vide = on ne touche à rien et la
    # distribution garde ses pools publics. Sur un réseau qui ne sort pas librement,
    # ces pools sont injoignables et la machine dérive en silence — or l'heure est
    # une dépendance dure de Kerberos : au-delà de cinq minutes d'écart, la jonction
    # au domaine et toute authentification AD échouent, avec des messages qui ne
    # parlent jamais d'horloge. Viser les contrôleurs de domaine résout les deux
    # problèmes à la fois : ils sont joignables en interne, et ce sont eux qui font
    # référence pour l'AD.
    ntp_servers: str = Field(default="")
    # Miroir Debian/Ubuntu à utiliser à la place de celui par défaut de l'image.
    # Vide = miroir d'origine. Utile quand le pare-feu n'autorise QUE certaines
    # destinations : l'image cloud pointe vers archive.ubuntu.com, qui n'est pas
    # forcément celui que le réseau laisse passer.
    apt_mirror: str = Field(default="")
    # Proxy/cache apt (ex. http://apt-cache.local:3142). Vide = accès direct.
    apt_proxy: str = Field(default="")
    # Gabarit materiel des VM creees avec ce profil. Sert de valeur par defaut au
    # formulaire de creation : un profil « serveur de fichiers » n'a pas les memes
    # besoins qu'un poste, et les resaisir a chaque VM est une source d'erreur.
    vm_vcpus: int = Field(default=2)
    vm_ram_mb: int = Field(default=2048)
    vm_disk_gb: int = Field(default=20)
    # Second disque, monte sur /data au premier demarrage. 0 = pas de disque de
    # donnees. Separer systeme et donnees est la norme sur un serveur : on peut
    # redimensionner, sauvegarder ou reinstaller l'un sans toucher a l'autre.
    vm_data_disk_gb: int = Field(default=0)
    # Linux : poser un mot de passe root aleatoire, stocke chiffre cote OSIRIS.
    # Acces de SECOURS par la console quand le reseau ou SSH est tombe. Root
    # reste interdit en SSH : ce mot de passe ne sert qu'en local.
    set_root_password: bool = Field(default=False)
    # Profil WithSecure (politique : Bureau, Direction...) a poser a la place de
    # celui de l'organisation. Vide = celui de l'organisation. La CLE, elle, vient
    # toujours de l'organisation : c'est elle qui designe le client. Voir licences.py.
    withsecure_profile_id: str = Field(default="")
    # Etiquette GLPI a envoyer a la place de celle de l'organisation : un meme
    # domaine pour deux entites GLPI (Orion Nord / Orion Sud), une
    # par profil. Vide = celle de l'organisation. Migration 0055.
    glpi_tag: str = Field(default="")


class Hypervisor(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    organization_id: Optional[int] = Field(default=None, foreign_key="organization.id")
    name: str                              # "Proxmox Production"
    type: str = Field(default="proxmox")   # extensible : "proxmox" pour l'instant
    url: str                               # "https://proxmox.local:8006"
    token_id: str = Field(default="")     # "osiris@pve!osiris-token"
    token_secret: str = Field(default="") # chiffré Fernet
    # Verification du certificat TLS. Par defaut ACTIVEE : le jeton porte des droits
    # de vie et de mort sur les VM, et sur une session non verifiee il suffit de se
    # placer sur le chemin OSIRIS↔hyperviseur pour le recolter. La desactiver reste
    # possible (Proxmox s'installe avec un certificat auto-signe) mais c'est un choix
    # explicite, journalise a chaque appel.
    tls_verify: bool = Field(default=True)
    # Certificat de l'AUTORITE qui signe celui de l'hyperviseur, au format PEM.
    #
    # Un cluster Proxmox cree sa propre autorite a l'installation (« PVE Cluster
    # Manager CA ») et signe deja un certificat par noeud. Aucun magasin public ne
    # la connait, d'ou l'echec de la verification et le reflexe de la desactiver.
    # Coller cette autorite ici suffit a rendre le certificat verifiable : pas de
    # Let's Encrypt, pas de nom de domaine, pas d'autorite a fabriquer.
    #
    # Ce n'est PAS un secret — un certificat d'autorite est public par nature, il
    # ne sert qu'a verifier des signatures. Il est donc stocke en clair, contrairement
    # a `token_secret`. Le chiffrer donnerait l'illusion de proteger quelque chose.
    #
    # Vide = on s'en remet au magasin systeme (cf. `tls_verify`).
    ca_cert: str = Field(default="")
    # Pool Proxmox d'accueil des VM creees par OSIRIS. Vide = pas de pool.
    #
    # C'est le BORNAGE du rayon d'action : en attribuant le role du jeton sur
    # `/pool/<ce pool>` plutot que sur `/`, l'hyperviseur refuse lui-meme toute
    # action sur une VM qu'OSIRIS n'a pas creee. Un bug d'OSIRIS ne peut alors plus
    # toucher une VM de production, meme en visant le bon numero. Defense en
    # profondeur : c'est la meme garantie que `vm_uuid`, mais rendue par la
    # plateforme au lieu du code.
    pool: str = Field(default="")
    snippets_storage: str = Field(default="")    # nom du stockage Proxmox avec content-type "snippets" (ex: "local")
    # Adresse d'OSIRIS telle que la voient les VM DE CET HYPERVISEUR. Vide = la
    # variable globale OSIRIS_BASE_URL. Indispensable des qu'on deploie sur un
    # second site : l'URL est gravee dans les scripts de premier demarrage, et
    # une VM qui ne l'atteint pas ne rappelle jamais OSIRIS — elle reste
    # eternellement « en attente » sans que rien n'explique pourquoi.
    callback_url: str = Field(default="")
    # Collecteur Zabbix des VM DE CET HYPERVISEUR. Vide = celui de l'organisation
    # de la machine.
    #
    # Le collecteur depend de l'endroit ou la machine TOURNE, pas de son
    # proprietaire : chaque site a son propre proxy Zabbix, et une VM doit parler a
    # celui de son site, quel que soit le client a qui elle appartient. Porte par la
    # seule organisation, le champ ne pouvait pas exprimer trois sites — toutes les
    # VM visaient le proxy d'un site unique, ce qui obligeait a ouvrir un flux de
    # supervision a travers chaque pare-feu traverse. Vise depuis l'hyperviseur, le
    # collecteur est presque toujours un voisin du meme sous-reseau : aucune regle.
    zabbix_server: str = Field(default="")
    # Acces SSH propres au SITE, poses sur chaque VM Linux de cet hyperviseur en
    # plus de ce que porte le profil. Comme le collecteur, ils dependent de
    # l'endroit ou la VM TOURNE : chaque site a son serveur d'administration (PXE,
    # bastion) qui doit pouvoir entrer, quel que soit le profil choisi.
    #
    # Cles publiques (une par ligne) posees chez ROOT, en cle uniquement
    # (`PermitRootLogin prohibit-password`) : root n'a jamais de mot de passe.
    ssh_root_keys: str = Field(default="")
    # Mot de passe aleatoire pour le compte d'administration du profil, conserve
    # chiffre sur la fiche (a la place du mot de passe root de secours) et
    # autorise en SSH pour CE compte seulement. L'acces « au cas ou » quand
    # aucune cle n'est sous la main.
    ssh_password_login: bool = Field(default=False)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Application(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str                              # "Google Chrome"
    winget_id: str   = Field(default="")  # "Google.Chrome" — vide si pas de package Windows
    apt_package: str = Field(default="")  # "google-chrome-stable" — vide si pas de package Linux
    category: str    = Field(default="tools")  # browser | tools | security | office | media | dev | comm | remote
    icon: str        = Field(default="📦")
    # Installeur custom Windows (au lieu de winget) : pour les apps a licence/enrolement
    # comme WithSecure. Le MSI/EXE est heberge sous backend/static/installers/ et servi
    # par OSIRIS ; le firstboot le telecharge et lance la commande silencieuse.
    install_type: str    = Field(default="winget")  # "winget" | "msi" | "exe"
    installer_file: str  = Field(default="")        # nom du fichier sous static/installers/
    install_args: str    = Field(default="")        # args silencieux (ex: "/qn VOUCHER=... LANGUAGE=fr")
    installer_config_file: str = Field(default="")  # fichier compagnon telecharge a cote (ex: config XML de l'ODT Office)
    detect_name: str     = Field(default="")        # chaine cherchee dans le registre pour le smoke test (si le nom installe differe du nom affiche)
    # Crochet de post-installation LINUX : script bash execute juste apres l'apt-get
    # install du paquet, dans le firstboot. Pendant Linux de installer_config_file,
    # qui est exclusivement Windows. Sans lui on sait poser un paquet mais pas le
    # configurer — bloquant pour tout ce qui a besoin d'un fichier de conf (agent
    # Zabbix, exporters, VPN...). Le script tourne en root, `set -e` non impose.
    linux_post_install: str = Field(default="")
    # D'OU vient le logiciel sous Linux (migration 0051). `apt_package` reste son
    # identifiant : paquet(s) apt, nom du snap, ou nom de l'outil pour une
    # installation a la premiere connexion.
    #   apt         : depots Ubuntu
    #   depot       : depot de l'editeur ; `linux_repo` = ligne « deb ... » (avec
    #                 {cle} a la place du trousseau) ou « ppa:proprio/nom » ;
    #                 `linux_repo_key` = URL https de sa cle de signature
    #   deb         : paquet .deb telecharge depuis `linux_repo` (URL https)
    #   snap        : snap `apt_package` (`snap_classic` = confinement classique)
    #   utilisateur : `linux_user_script` lance une fois par personne, a sa
    #                 premiere connexion, dans SON dossier, sans aucun droit admin
    linux_source: str = Field(default="apt")
    linux_repo: str = Field(default="")
    linux_repo_key: str = Field(default="")
    snap_classic: bool = Field(default=False)
    linux_user_script: str = Field(default="")


class Machine(SQLModel, table=True):
    # RESERVATION de l'identifiant de VM : deux fiches ne peuvent pas revendiquer le
    # meme numero sur le meme hyperviseur. `cluster/nextid` rend le plus petit
    # identifiant libre SANS le reserver ; deux creations simultanees recevaient donc
    # le meme numero, la premiere creait la VM, et le rollback de la seconde purgeait
    # la VM de la premiere. Cet index fait echouer la seconde fiche AVANT le moindre
    # appel a l'hyperviseur — c'est la reservation qui manquait.
    # Partiel (`> 0`) : les machines physiques portent toutes `proxmox_vm_id = 0` et
    # doivent rester aussi nombreuses qu'on veut.
    __table_args__ = (
        Index(
            "ix_machine_vm_reservation", "hypervisor_id", "proxmox_vm_id",
            unique=True,
            postgresql_where=text("proxmox_vm_id > 0"),
            sqlite_where=text("proxmox_vm_id > 0"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    # MAC PROPRE AU PC : identite permanente, obligatoire. C'est elle qui sert de cle
    # a toute l'API (/machines/{mac}/...) et qui est gravee dans les scripts generes.
    mac: str = Field(index=True, unique=True)
    # MAC de l'ADAPTATEUR USB-Ethernet utilise pour CE deploiement : facultative, et
    # TRANSITOIRE. Un meme dongle sert a deployer plusieurs machines a la suite, donc
    # OSIRIS l'OUBLIE (remise a None) des que la machine passe en "deployed" : le
    # dongle redevient immediatement reutilisable sur une autre fiche.
    # Unique + nullable : Postgres autorise plusieurs NULL, donc autant de machines
    # sans dongle qu'on veut, mais un dongle donne ne peut etre revendique que par
    # une seule machine a la fois (evite une identification ambigue en WinPE).
    deploy_mac: Optional[str] = Field(default=None, index=True, unique=True, nullable=True)
    client: str
    os: str
    hostname: str
    ou: str = Field(default="")
    password_hash: Optional[str] = Field(default=None)
    status: str = Field(default="pending")
    deployed_at: Optional[datetime] = Field(default=None)
    organization_id: Optional[int] = Field(default=None, foreign_key="organization.id")
    profile_id: Optional[int] = Field(default=None, foreign_key="profile.id")
    # Inventaire materiel (collecte au premier demarrage)
    # Indexé : sert d'identité STABLE au déploiement (lookup depuis WinPE), la MAC
    # n'identifiant plus la machine dès qu'on passe par un adaptateur USB-Ethernet.
    hw_serial: str = Field(default="", index=True)
    hw_model: str = Field(default="")
    # Identifiant matériel constructeur (Win32_ComputerSystemProduct.Name). Chez
    # Lenovo c'est le MTM ("20S6CTO1WW") dont les 4 premiers caractères désignent
    # le Machine Type — la seule façon fiable de distinguer un T15 d'un T15g, que
    # le nom commercial confond. Chez Dell/HP il vaut le nom commercial, sans mal :
    # le rapprochement par nom y fonctionne déjà.
    hw_sysid: str = Field(default="", index=True)
    hw_ram_gb: int = Field(default=0)
    hw_disk_gb: int = Field(default=0)     # taille du disque systeme (Go)
    hw_disk_type: str = Field(default="")  # type de disque (SSD NVMe, SSD (SATA), HDD...)
    hw_cpu: str = Field(default="")        # type/modele du processeur
    # BitLocker (Windows uniquement) - chiffres Fernet
    bitlocker_key: str = Field(default="")
    bitlocker_pin: str = Field(default="")
    # Mot de passe administrateur local (LAPS) - chiffre Fernet
    laps_password: str = Field(default="")
    laps_rotated_at: Optional[datetime] = Field(default=None)
    # Utilisateur final affecte a cette machine (optionnel)
    user_name: str = Field(default="")
    user_email: str = Field(default="")
    # Adressage IP fixe, applique par cloud-init au premier demarrage. Vide =
    # DHCP. Indispensable des qu'on deploie sur un VLAN serveur : ils sont
    # rarement servis par un DHCP, et une VM sans bail demarre, tourne, et ne
    # rappelle jamais OSIRIS sans que rien ne l'explique.
    ip_cidr: str = Field(default="")        # ex. "203.0.113.60/24"
    gateway: str = Field(default="")        # ex. "203.0.113.1"
    dns_servers: str = Field(default="")    # separes par des virgules

    # Supervision Zabbix : activee par defaut, l'agent n'est reellement installe que
    # si l'organisation de la machine a un zabbix_server renseigne.
    supervised: bool = Field(default=True)
    # Notes libres
    notes: str = Field(default="")
    # Script propre a CETTE machine, execute a la fin du premier demarrage, apres
    # celui du profil. Le profil porte le socle commun a un type de machine ; ce
    # champ porte ce qui ne vaut que pour celle-ci — amorcer un role applicatif,
    # l'enregistrer dans un inventaire, declencher une configuration externe.
    # Les deux se cumulent au lieu de s'exclure : on ne recopie pas le socle pour
    # ajouter trois lignes.
    #
    # C'est du code execute en ROOT sur la machine, et il est aussi grave dans la
    # configuration de la VM cote hyperviseur (guestinfo vSphere, snippet Proxmox) :
    # y faire CHERCHER un secret, jamais l'y ecrire.
    post_script: str = Field(default="")
    # Smoke tests post-deploiement
    smoke_status: str = Field(default="")   # "" | "ok" | "warnings"
    smoke_results: str = Field(default="")  # JSON : [{"name": "...", "ok": true, "detail": "..."}]
    # IPv4 que la machine a CONSTATÉE sur elle-même au premier démarrage (route par
    # défaut), remontée avec ses tests. Seule source en DHCP quand l'hyperviseur ne
    # peut pas la lire (pas d'agent invité, machine physique). Peut avoir changé
    # depuis : la date dit de quand elle date.
    ip_constatee: str = Field(default="")
    ip_constatee_at: Optional[datetime] = Field(default=None)
    # Pack de drivers a injecter au deploiement (choisi/confirme par l'operateur).
    # Si defini + pack telecharge : injection ciblee ; sinon fallback = tout le dossier drivers.
    driver_pack_id: Optional[int] = Field(default=None, foreign_key="driver_pack.id")
    # VM (Proxmox) - vide pour les machines physiques
    hypervisor_id: Optional[int] = Field(default=None, foreign_key="hypervisor.id")
    proxmox_vm_id: int = Field(default=0)   # ID de la VM dans Proxmox (ex: 101), 0 = physique
    proxmox_node: str = Field(default="")   # noeud Proxmox sur lequel tourne la VM
    # Bridge (Proxmox) / port group (vSphere) sur lequel la VM est raccordee.
    # Sert a proposer l'adressage des DEPLOIEMENTS SUIVANTS sur le meme reseau : la
    # plupart des bridges d'un noeud n'ont aucune adresse IP (le noeud n'est pas sur
    # ce VLAN), donc l'hyperviseur ne sait pas dire quelle est la passerelle ni le
    # DNS. Ce que nous avons deploye nous, si.
    vm_bridge: str = Field(default="")
    # Disques supplémentaires d'une VM Linux, en JSON (cf. disques.py) : taille,
    # point de montage, libellé, LVM, système de fichiers. C'est CETTE liste que
    # lit le premier démarrage — il lisait la taille du profil, pas celle
    # demandée, et un disque ajouté au formulaire n'était jamais formaté.
    # « » = fiche antérieure à la liste : le profil fait encore foi.
    disques: str = Field(default="")
    # Compte d'une personne précise sur CETTE VM (cf. comptes.py), en JSON : nom,
    # clé SSH, sudo. Relu par le premier démarrage, y compris lors d'un
    # redéploiement. « » = aucun.
    compte: str = Field(default="")
    # Découpage LVM d'un clone de gabarit LVM (cf. disques.py) : taille de « / »
    # et du swap, relues par le premier démarrage. Les `disques` sont alors des
    # LV du même groupe, pas des disques séparés. None = hors découpage LVM.
    root_gb: Optional[int] = Field(default=None)
    swap_gb: Optional[int] = Field(default=None)
    # Empreinte (SHA-256) du jeton de la machine, cf. jetons.py. Vide = aucun jeton
    # remis depuis l'ouverture de la fenêtre : la prochaine demande de script en
    # recevra un. Le jeton en clair n'est JAMAIS en base.
    jeton_hash: str = Field(default="")
    # Un redéploiement ne jette pas le jeton : il le marque « à renouveler ». La
    # machine le présente encore une fois, il est vérifié puis remplacé.
    jeton_renouveler: bool = Field(default=False)
    # VM clonée d'un gabarit scellé avec l'agent actuel, qui sait lire son jeton :
    # un appel SANS jeton y est refusé, même en mode transition.
    jeton_exige: bool = Field(default=False)
    # ANCRE D'IDENTITE de la VM : l'UUID SMBIOS que l'hyperviseur lui a genere.
    #
    # `proxmox_vm_id` ne suffit PAS a designer une VM dans le temps : `nextid` rend
    # le plus petit identifiant libre, donc Proxmox RECYCLE les numeros. Une VM
    # supprimee a la main sans retirer la fiche laisse un numero qui repart au
    # tourniquet, et la fiche se met alors a designer la VM de quelqu'un d'autre.
    # Toute action destructrice (purge, rollback de snapshot, retour sur le CD
    # WinPE = reinstallation) frapperait la mauvaise machine.
    #
    # L'UUID, lui, est genere a la creation, unique, et un clone en recoit un neuf.
    # On le compare avant CHAQUE ecriture : c'est ce qui rend l'identifiant sur
    # lequel on agit verifiable. Vide sur les fiches anterieures a ce garde-fou et
    # sur les machines physiques : on retombe alors sur le nom (cf. `_ident_vm`).
    vm_uuid: str = Field(default="")
    # Numero du deploiement en cours, incremente a chaque repassage en "pending".
    # Sert a regrouper les lignes de DeployLogLine : relancer un deploiement ouvre un
    # nouveau journal sans effacer celui de la tentative precedente.
    deploy_log_run: int = Field(default=1)
    # Instant (UTC naif) ou /boot a envoye WinPE a ce PC, remis a None des que WinPE
    # rappelle OSIRIS (/winpe-auto). Tant qu'il est renseigne, WinPE n'a pas donne
    # signe de vie : c'est ce que surveille `_tour_winpe`. Sans lui, un PC dont le
    # firmware refuse WinPE repartait sur son propre Windows et la fiche restait
    # « deploying » pour toujours, sans un mot (5 PC Orion le 17/11/2026).
    winpe_envoye_le: Optional[datetime] = Field(default=None)
    # Date de creation de la FICHE (pas du deploiement : voir `deployed_at`).
    #
    # Sans elle, une fiche restee « pending » etait indetectable : rien ne disait
    # depuis quand elle attendait. Un clone dont l'agent ne rappelle jamais ne
    # produit aucun evenement, aucune ligne de journal et aucune erreur — la
    # panne du 25/08 est restee invisible onze minutes cote operateur, puis deux
    # semaines cote serveur. C'est ce repere qui permet a `/health` de nommer un
    # deploiement muet au lieu de le laisser se confondre avec une fiche neuve.
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # ACQUITTEMENT de « À traiter » : un opérateur a vu le souci et le retire de la
    # liste. On acquitte UNE RAISON précise, telle que la liste l'affiche
    # (« tests en échec : WithSecure ») : si la raison change, la machine revient
    # d'elle-même. Un redéploiement l'efface (`_open_new_deploy_run`). Sans lui,
    # un souci réglé à la main restait « à traiter » pour toujours, puisque OSIRIS
    # ne pouvait pas voir qu'on s'en était occupé.
    acquitte_raison: str = Field(default="")
    acquitte_note: str = Field(default="")
    acquitte_par: str = Field(default="")
    acquitte_le: Optional[datetime] = Field(default=None)


class OsImage(SQLModel, table=True):
    __tablename__ = "os_image"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str                              # "Ubuntu 24.04 LTS"
    version: str                           # "24.04"
    os: str                                # "ubuntu"
    iso_url: str                           # URL de téléchargement
    nfs_path: str  = Field(default="")    # /srv/nfs/ubuntu-24.04
    wim_name: str  = Field(default="")    # Windows : nom du .wim cible sur le partage SMB
                                          # (vide = install.wim). Permet de faire coexister
                                          # plusieurs images Windows (client / Server) sur le partage.
    status: str    = Field(default="queued")   # queued/downloading/extracting/ready/failed
    progress: int  = Field(default=0)     # 0-100 pendant le téléchargement
    error: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DriverPack(SQLModel, table=True):
    __tablename__ = "driver_pack"

    id: Optional[int] = Field(default=None, primary_key=True)
    vendor: str = Field(index=True)       # "dell", "hp", "lenovo"
    model: str = Field(index=True)        # "OptiPlex 7090" (nom original Dell)
    model_key: str = Field(index=True)    # "optiplex7090" (normalisé pour la recherche)
    os_code: str                          # "Windows11" ou "Windows10"
    download_url: str                     # URL complète chez Dell
    size_mb: int = Field(default=0)
    local_path: str = Field(default="")  # /srv/data/windows/drivers/dell/optiplex7090/
    status: str = Field(default="available")  # available / downloading / ready / error
    error: str = Field(default="")        # raison de l'échec quand status == "error"
    # Identifiants matériel publiés par le constructeur, en minuscules, séparés par
    # des virgules. Dell = systemID ("092f") ; HP = SystemId carte mère ("81c3,8396") ;
    # Lenovo = Machine Type ("20s6,20s7"). Permet de désigner le bon pack sans passer
    # par le nom commercial — c'est une lettre qui sépare un T15 d'un T15g.
    hw_ids: str = Field(default="", index=True)
    # « Réseau seul » : n'injecter hors-ligne QUE les pilotes réseau de ce pack,
    # pas le pack entier. Le pack HP complet (22H2) injecté dans une image récente
    # (Windows 11 24H2/25H2) fige la passe PnP de sysprep — « SPPNP … Waiting for
    # device installation to start, Total = 0 » en boucle, puis « l'ordinateur a
    # redémarré de manière inattendue » (constaté sur EliteBook 840 G9 le 29/09).
    # Injecter seulement la carte réseau suffit au firstboot pour joindre OSIRIS ;
    # le reste des pilotes arrive ensuite en ligne (Windows Update / inbox).
    network_only: bool = Field(default=False)
    catalog_updated: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DeployLogLine(SQLModel, table=True):
    """Une ligne du journal de deploiement, postee en direct par WinPE ou le firstboot.

    Persistee, et non plus gardee dans un dict en memoire : le journal survit ainsi au
    redemarrage du backend comme a un simple F5, et surtout il reste consultable APRES
    le deploiement — c'est precisement la qu'on en a besoin, la fenetre WinPE ayant
    disparu avec la machine qui reboote.
    """
    __tablename__ = "deploy_log_line"

    id: Optional[int] = Field(default=None, primary_key=True)
    mac: str = Field(index=True)
    # Deploiement auquel appartient la ligne (cf. Machine.deploy_log_run).
    run: int = Field(default=1, index=True)
    # UTC *naif*, et pas `datetime.now(timezone.utc)` : la colonne Postgres est un
    # TIMESTAMP WITHOUT TIME ZONE, dans lequel un datetime avise est converti vers le
    # fuseau de la session — on y stockait donc l'heure LOCALE, alors que le texte de
    # `line` est horodate en UTC. Deux heures d'ecart dans le meme fichier, et un
    # export .txt qui annoncait « UTC » en affichant autre chose (constate le 04/08).
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )
    line: str


class DeploymentEvent(SQLModel, table=True):
    __tablename__ = "deployment_event"

    id: Optional[int] = Field(default=None, primary_key=True)
    mac: str = Field(index=True)
    hostname: str = Field(default="")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), index=True)
    status: str   # "pending" | "deploying" | "deployed" | "failed"
    os: str       = Field(default="")
    profile_name: str = Field(default="")


class AuditLog(SQLModel, table=True):
    __tablename__ = "audit_log"

    id: Optional[int] = Field(default=None, primary_key=True)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), index=True)
    user_id: Optional[int] = Field(default=None)       # pas de FK : si l'user est supprimé, le log reste
    user_email: str                                     # dénormalisé pour la même raison
    action: str = Field(index=True)                    # "login", "create_machine", etc.
    target_mac: Optional[str] = Field(default=None)   # pour les actions sur une machine
    details: Optional[str] = Field(default=None)       # JSON sérialisé


# ── Connexion base de données ─────────────────────────────────────────────────
# DATABASE_URL peut etre defini directement (tests, Docker, Heroku...).
# Sinon, reconstruit depuis les variables individuelles.
if os.environ.get("DATABASE_URL"):
    DATABASE_URL = os.environ["DATABASE_URL"]
    engine = create_engine(DATABASE_URL, echo=False,
                           connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {})
else:
    db_password  = urllib.parse.quote_plus(os.environ["DB_PASSWORD"])
    db_user      = os.environ["DB_USER"]
    db_host      = os.environ["DB_HOST"]
    db_name      = os.environ["DB_NAME"]
    DATABASE_URL = f"postgresql://{db_user}:{db_password}@{db_host}/{db_name}"
    engine       = create_engine(DATABASE_URL, echo=False)


def init_db():
    # Les migrations de schema sont gerees par Alembic (alembic upgrade head).
    # create_all reste ici comme filet de securite pour le dev local sans Alembic.
    SQLModel.metadata.create_all(engine)


class GabaritOsiris(SQLModel, table=True):
    """Un modèle d'hyperviseur qui porte l'agent OSIRIS.

    Rien, côté hyperviseur, ne distingue un gabarit OSIRIS d'un autre modèle : la
    liste proposait tout, et un clone NU d'un modèle sans agent ne rappelle jamais
    — la fiche reste « pending » sans une ligne. Le nom ne suffit pas à trier
    (« osiris-…-old » porte l'ancien agent). L'identité retenue est l'UUID SMBIOS
    de la VM scellée : il survit à la conversion en modèle, sur vSphere comme sur
    Proxmox, et chaque clone en reçoit un neuf.
    """
    __tablename__ = "gabarit_osiris"
    id: Optional[int] = Field(default=None, primary_key=True)
    uuid: str = Field(index=True, unique=True)     # minuscules, tel que la VM le lit
    # Empreinte du script d'amorçage gravé. Vide = marqué à la main depuis
    # l'interface : on sait que c'est un gabarit OSIRIS, pas avec quel agent.
    empreinte: str = Field(default="")
    os: str = Field(default="")                    # "linux" | "windows" | "" (inconnu)
    nom: str = Field(default="")                   # nom d'hôte au scellement, pour mémoire
    # Construit avec le groupe LVM « osiris » : ses clones naissent sur UN disque,
    # découpé au premier démarrage. Déclaré à la main (Infrastructure › Gabarits).
    lvm: bool = Field(default=False)
    scelle_le: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class CaptureJob(SQLModel, table=True):
    """Une capture en cours ou terminée, tant qu'un administrateur ne l'a pas retirée.

    En base et pas seulement en mémoire : c'est elle qui fait servir à WinPE le
    script de capture plutôt que celui de déploiement, qui effacerait le disque
    de la machine de référence. Elle doit donc survivre à un redémarrage de l'API.
    """
    __tablename__ = "capture_job"

    mac: str = Field(primary_key=True)
    wim_name: str
    status: str                        # waiting | capturing | done | failed
    registered_at: str
    finished_at: str = Field(default="")
    error: str = Field(default="")
    # Statut de la machine avant la capture, rendu à la fin. Vide = rien à rendre.
    statut_avant: str = Field(default="")


class Site(SQLModel, table=True):
    """Un site distant et son cache.

    Le cache porte l'adresse d'OSIRIS sur la prise d'installation du site : il sert
    sur place l'image, WinPE et les pilotes, et relaie le reste. Il les recopie
    chaque nuit depuis OSIRIS, puis rend compte ici. Sans ce compte rendu, un cache
    en retard d'une image installerait l'ancienne sans que personne ne le sache.
    """
    __tablename__ = "site"
    id: Optional[int] = Field(default=None, primary_key=True)
    nom: str = Field(unique=True)                  # « Paris », tel qu'affiché
    # Empreinte du jeton du cache (cf. jetons.py) : c'est lui qui identifie le site
    # quand le cache rend compte, jamais un nom qu'on pourrait deviner.
    jeton_empreinte: str = Field(default="")
    cree_le: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # Dernier compte rendu, réussi ou non, et dernière copie réussie.
    rapport_le: Optional[datetime] = Field(default=None)
    copie_reussie_le: Optional[datetime] = Field(default=None)
    erreur: str = Field(default="")                # vide si la dernière copie a réussi
    # La copie a été coupée par la fin de sa fenêtre de nuit : ce qui est reçu est
    # gardé et la nuit suivante reprend. Normal pour une première copie — ce n'est
    # pas une panne, et l'interface ne doit pas l'afficher comme telle.
    inachevee: bool = Field(default=False)
    duree_s: int = Field(default=0)
    octets_recus: int = Field(default=0)
    # JSON : [{"nom": "install.wim", "taille": 123, "mtime": 1700000000}] — les
    # images Windows présentes sur le cache, comparées à celles d'OSIRIS.
    images: str = Field(default="[]")


class Reglage(SQLModel, table=True):
    """Un réglage du serveur saisi dans l'interface (Zabbix, GLPI, adresse HTTPS).

    Absent = c'est la ligne du `.env` qui s'applique : la table ne contient que ce
    qu'un opérateur a VOULU fixer, et l'écran dit d'où vient chaque valeur. La clé
    est le nom de la variable du `.env` qu'elle remplace (cf. reglages.py). Un
    secret (jeton Zabbix) est chiffré par FERNET_KEY, comme ceux des hyperviseurs.
    """
    __tablename__ = "reglage"
    cle: str = Field(primary_key=True)
    valeur: str = Field(default="")
    modifie_le: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    modifie_par: str = Field(default="")
