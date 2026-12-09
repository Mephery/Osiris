#!/usr/bin/env bash
# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
#
# Installe OSIRIS (le manager) sur un Debian 12 neuf, depuis le depot clone en
# /opt/osiris. Voir deploy/manager/README.md.
#
#   installer-manager.sh installer --adresse-pc <ip> --adresse-admin <ip|nom> [options]
#   installer-manager.sh verifier
#   installer-manager.sh mettre-a-jour [version] [--forcer] [--oui]
#   installer-manager.sh revenir [dossier de sauvegarde] [--oui]
#   installer-manager.sh cle-a-l-abri
#   installer-manager.sh diagnostic
#
#   --adresse-pc <ip>        OSIRIS_IP : l'adresse a laquelle les PC joignent OSIRIS
#   --adresse-admin <ip|nom> adresse de l'interface pour les administrateurs (HTTPS)
#   --mode manager-seul      (defaut) les PC demarrent derriere des caches de site,
#                            qui portent --adresse-pc ; ce serveur n'a ni DHCP ni TFTP
#   --mode tout-en-un        ce serveur fait aussi le DHCP, le TFTP et le partage
#                            des images sur --carte-installation, qui porte deja
#                            --adresse-pc
#   --carte-installation <if>   (tout-en-un) carte du reseau d'installation
#   --passerelle <ip>        (tout-en-un) routeur du reseau d'installation, donne aux
#                            PC : sans lui, Windows installe ne sort pas de ce reseau
#   --dns <ip,ip>            (tout-en-un) DNS donnes aux PC (ceux du domaine)
#   --reseaux-admin <cidr,...>  reseaux autorises sur l'interface (defaut : prives)
#   --email-admin <adresse>  compte administrateur initial (defaut admin@osiris.local)
#   --version <version>      version a installer (defaut : la derniere publiee)
#
# Peut etre relance : rien n'est ecrase qui ne doive l'etre. Le .env existant, en
# particulier, n'est JAMAIS regenere : il porte la cle qui dechiffre les mots de
# passe en base.
set -euo pipefail

# La mise a jour remplace ce script pendant qu'il tourne, et bash lit ses scripts
# au fil de l'execution : on se relance depuis une copie, que le changement de
# version ne touchera pas.
if { [ "${1:-}" = mettre-a-jour ] || [ "${1:-}" = revenir ]; } && [ -z "${OSIRIS_DEPUIS_COPIE:-}" ]; then
    COPIE=$(mktemp /tmp/osiris-maj.XXXXXX)
    cp "$0" "$COPIE"; chmod 700 "$COPIE"
    OSIRIS_DEPUIS_COPIE=1 exec bash "$COPIE" "$@"
fi

DEPOT=/opt/osiris
SAUVEGARDES=/var/backups/osiris
JOURNAL_MAJ=/var/log/osiris-mises-a-jour.log
GARDER_SAUVEGARDES=5
ICI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Binaires de demarrage reseau, telecharges aux sources officielles et verifies.
# Changer de version = changer l'URL ET l'empreinte, apres un essai sur le banc
# (deploy/banc-test) jusqu'au chargement de WinPE.
IPXE_URL=https://github.com/ipxe/ipxe/releases/download/v2.0.0/ipxeboot.tar.gz
IPXE_SHA256=01a526d4cc791fc30362259c609d6c506cc64a7bdff51b9a5eb788354e17eee1
WIMBOOT_URL=https://github.com/ipxe/wimboot/releases/download/v2.9.0/wimboot
WIMBOOT_SHA256=5f067ccdc4d084d5bf77b6c853bd0f8402dfc2b4cd1b103d358993ae97fae8e3
# curl pour Windows : WinPE le copie depuis le partage « windows » pour demander a
# OSIRIS quelle machine il est. Sans lui, chaque PC s'arrete sur « machine non
# reconnue » (constate a la repetition du 09/12 : il n'etait depose a la main que
# sur le serveur d'origine). Build officiel de curl.se, figee sur celle eprouvee.
CURL_WIN_URL=https://curl.se/windows/dl-8.21.0_2/curl-8.21.0_2-win64-mingw.zip
CURL_WIN_SHA256=2a3e951f522be7d9a3a964be57e74ee15d19dd970bcc7b7843445089901a3ed4
CURL_EXE_SHA256=cbaa527ffb5be3da6b810e709b7d14a235bb6838656ca9d124d7e31b5f504246
# Module Dell (mot de passe BIOS des profils, sur materiel Dell) : le premier
# demarrage le prend sur OSIRIS. Paquet officiel de la PowerShell Gallery, fige ;
# son contenu est identique, fichier par fichier, a celui eprouve en production.
DELLBIOS_URL=https://www.powershellgallery.com/api/v2/package/DellBIOSProvider/2.10.2
DELLBIOS_SHA256=38468b02a72936c3ece59c7833e10da23f2cc0fab13e1f7f63b7eb1d2947c0e5

rouge() { printf '\033[31m%s\033[0m\n' "$*"; }
vert()  { printf '\033[32m%s\033[0m\n' "$*"; }
etape() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
refus() { rouge "REFUS : $*" >&2; exit 1; }

ADRESSE_PC="" ADRESSE_ADMIN="" MODE=manager-seul CARTE="" DNS="" PASSERELLE="" VERSION_DEMANDEE=""
RESEAUX_ADMIN="10.0.0.0/8 172.16.0.0/12 192.168.0.0/16" EMAIL_ADMIN=admin@osiris.local

lire_options() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --adresse-pc)         ADRESSE_PC=$2; shift 2 ;;
            --adresse-admin)      ADRESSE_ADMIN=$2; shift 2 ;;
            --mode)               MODE=$2; shift 2 ;;
            --carte-installation) CARTE=$2; shift 2 ;;
            --passerelle)         PASSERELLE=$2; shift 2 ;;
            --dns)                DNS=$2; shift 2 ;;
            --reseaux-admin)      RESEAUX_ADMIN=${2//,/ }; shift 2 ;;
            --email-admin)        EMAIL_ADMIN=$2; shift 2 ;;
            --version)            VERSION_DEMANDEE=$2; shift 2 ;;
            *) refus "option inconnue : $1" ;;
        esac
    done
    [[ "$ADRESSE_PC" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || refus "--adresse-pc attend une adresse IPv4 (l'OSIRIS_IP que verront les PC)"
    [ -n "$ADRESSE_ADMIN" ] || refus "--adresse-admin manquant (adresse ou nom de ce serveur pour les administrateurs)"
    case "$MODE" in
        manager-seul) ;;
        tout-en-un)
            [ -n "$CARTE" ] || refus "--mode tout-en-un demande --carte-installation"
            # WinPE se contente du reseau d'OSIRIS ; c'est Windows installe qui a
            # besoin de sortir (domaine, mises a jour) et de resoudre le domaine.
            [[ "$PASSERELLE" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] \
                || refus "--mode tout-en-un demande --passerelle <ip> : le routeur du reseau d'installation"
            [ -n "$DNS" ] || refus "--mode tout-en-un demande --dns <ip,ip> : les DNS du domaine, que les PC utiliseront" ;;
        *) refus "--mode attend manager-seul ou tout-en-un" ;;
    esac
}

# Compte qui administre : il garde la main sur le code et les fichiers generes.
ADMIN_UNIX=${SUDO_USER:-root}
en_admin() { if [ "$ADMIN_UNIX" = root ]; then "$@"; else sudo -u "$ADMIN_UNIX" -H "$@"; fi; }

# ── Etapes ──────────────────────────────────────────────────────────────────

paquets() {
    local liste=(git python3-venv postgresql redis-server caddy rsync curl acl openssl
                 p7zip-full innoextract xorriso wimtools zstd)
    [ "$MODE" = tout-en-un ] && liste+=(dnsmasq samba iputils-arping busybox)
    DEBIAN_FRONTEND=noninteractive apt-get update -q
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q "${liste[@]}"
    # Node 22 : Debian 12 ne fournit que Node 18, trop ancien pour le build (Vite).
    local majeur; majeur=$(node --version 2>/dev/null | sed -E 's/^v([0-9]+).*/\1/' || true)
    if [ "${majeur:-0}" -lt 22 ]; then
        curl -fsSL https://deb.nodesource.com/setup_22.x -o /tmp/nodesource_setup.sh
        bash /tmp/nodesource_setup.sh >/dev/null
        DEBIAN_FRONTEND=noninteractive apt-get install -y -q nodejs
    fi
}

compte_de_service() {
    # L'API repond a des machines non authentifiees : jamais sous un compte qui a sudo.
    id osiris >/dev/null 2>&1 || useradd --system --user-group --home-dir /var/lib/osiris \
        --create-home --shell /usr/sbin/nologin osiris
    [ "$ADMIN_UNIX" != root ] && usermod -aG osiris "$ADMIN_UNIX"
    install -d -m 2775 -o osiris -g osiris /srv/data /srv/data/windows /srv/data/windows/winpe-drivers
    install -d -m 2770 -o osiris -g osiris /srv/data/captures
    install -d -m 755 /srv/tftp
    for d in "$DEPOT/backend/static" /srv/data; do
        install -d "$d"
        setfacl -R -m "u:osiris:rwX" "$d"
        find "$d" -type d -exec setfacl -m "d:u:osiris:rwX" {} +
        if [ "$ADMIN_UNIX" != root ]; then
            setfacl -R -m "u:$ADMIN_UNIX:rwX" "$d"
            find "$d" -type d -exec setfacl -m "d:u:$ADMIN_UNIX:rwX" {} +
        fi
    done
    # Les images : modifiables par OSIRIS et l'administrateur, par personne d'autre.
    setfacl -m o::rx -m d:o::rx /srv/data/windows
}

fichier_env() {
    local env="$DEPOT/backend/.env"
    if [ -f "$env" ]; then
        echo "$env existe deja : conserve, secrets compris (il porte la cle de chiffrement)"
        return
    fi
    local pw_base pw_admin fernet jwt
    pw_base=$(openssl rand -hex 16)
    pw_admin=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)
    fernet=$("$DEPOT/backend/venv/bin/python" -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
    jwt=$(openssl rand -hex 32)
    sed -e "s|^DB_PASSWORD=.*|DB_PASSWORD=$pw_base|" \
        -e "s|^FERNET_KEY=.*|FERNET_KEY=$fernet|" \
        -e "s|^JWT_SECRET=.*|JWT_SECRET=$jwt|" \
        -e "s|^ADMIN_EMAIL=.*|ADMIN_EMAIL=$EMAIL_ADMIN|" \
        -e "s|^ADMIN_PASSWORD=.*|ADMIN_PASSWORD=$pw_admin|" \
        -e "s|^OSIRIS_BASE_URL=.*|OSIRIS_BASE_URL=http://$ADRESSE_PC|" \
        -e "s|^OSIRIS_IP=.*|OSIRIS_IP=$ADRESSE_PC|" \
        -e "s|^ALLOWED_ORIGINS=.*|ALLOWED_ORIGINS=|" \
        -e "s|^VITE_API_URL=.*|VITE_API_URL=|" \
        "$DEPOT/.env.example" > "$env"
    chown "$ADMIN_UNIX":osiris "$env"
    chmod 640 "$env"
    # Montre une fois : l'administrateur le change a la premiere connexion.
    echo "$pw_admin" > /root/osiris-mot-de-passe-initial
    chmod 600 /root/osiris-mot-de-passe-initial
    vert ".env cree (secrets generes) ; mot de passe admin initial dans /root/osiris-mot-de-passe-initial"
}

lire_env() { grep -E "^$1=" "$DEPOT/backend/.env" | head -1 | cut -d= -f2-; }

base_de_donnees() {
    local u pw n
    u=$(lire_env DB_USER); pw=$(lire_env DB_PASSWORD); n=$(lire_env DB_NAME)
    if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='$u'" | grep -q 1; then
        sudo -u postgres psql -q -c "CREATE USER \"$u\" PASSWORD '$pw'"
    fi
    if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='$n'" | grep -q 1; then
        sudo -u postgres createdb -O "$u" "$n"
    fi
    echo "base $n prete (compte $u)"
}

python_et_frontend() {
    # Le .lock, pas le .txt : les versions avec lesquelles OSIRIS passe ses tests.
    [ -x "$DEPOT/backend/venv/bin/python" ] || en_admin python3 -m venv "$DEPOT/backend/venv"
    en_admin "$DEPOT/backend/venv/bin/pip" install -q -r "$DEPOT/backend/requirements.lock"
    [ -f "$DEPOT/frontend/.env" ] || en_admin cp "$DEPOT/frontend/.env.example" "$DEPOT/frontend/.env"
    # La sortie de la construction est gardee : en cas d'echec, elle seule dit
    # pourquoi (sans elle, une mise a jour ratee n'affichait que « controle echoue »).
    local journal_build; journal_build=$(mktemp /tmp/osiris-construction.XXXXXX)
    if ! ( cd "$DEPOT/frontend" && en_admin npm ci --silent && en_admin npm run build ) >"$journal_build" 2>&1; then
        tail -25 "$journal_build" >&2
        refus "construction de l'interface impossible (journal complet : $journal_build)"
    fi
    rm -f "$journal_build"
    # Le code doit etre lisible par le compte de service.
    find "$DEPOT/backend" -path "$DEPOT/backend/venv" -prune -o ! -name .env -type f ! -perm -o=r -print0 \
        | xargs -0 -r chmod o+r
    echo "environnement Python et interface construits"
}

# Telecharge, verifie l'empreinte, et seulement alors met en place.
telecharger_verifie() {
    local url=$1 attendu=$2 dest=$3 vu
    curl -fsSL -o "$dest.tmp" "$url" || refus "telechargement impossible : $url"
    vu=$(sha256sum "$dest.tmp" | cut -d' ' -f1)
    if [ "$vu" != "$attendu" ]; then
        rm -f "$dest.tmp"
        refus "empreinte inattendue pour $url ($vu au lieu de $attendu) : fichier refuse"
    fi
    mv "$dest.tmp" "$dest"
}

# Serveur tout-en-un installe avant 2026.12.6 : son smb.conf n'a pas la detection
# des sessions mortes (voir reseau_installation). On l'ajoute sans toucher au reste.
samba_sessions_mortes() {
    [ -f /etc/samba/smb.conf ] && grep -q "^\[windows\]" /etc/samba/smb.conf || return 0
    grep -q "TCP_KEEPIDLE" /etc/samba/smb.conf && return 0
    sed -i 's|^\(\s*log file = /var/log/samba/log.%m\)$|\1\n    socket options = TCP_NODELAY SO_KEEPALIVE TCP_KEEPIDLE=30 TCP_KEEPINTVL=10 TCP_KEEPCNT=3\n    deadtime = 15|' /etc/samba/smb.conf
    systemctl reload smbd 2>/dev/null || true
    echo "partage : detection des sessions mortes ajoutee a smb.conf"
}

# Pose static/installers/DellBIOSProvider.zip (le module seul, sans l'emballage
# NuGet). Rien a faire s'il y est deja. A l'installation et a chaque mise a jour.
dell_bios_provider() {
    local cible="$DEPOT/backend/static/installers/DellBIOSProvider.zip" tmp
    [ -s "$cible" ] && return 0
    tmp=$(mktemp -d)
    telecharger_verifie "$DELLBIOS_URL" "$DELLBIOS_SHA256" "$tmp/dbp.nupkg"
    python3 - "$tmp/dbp.nupkg" "$tmp/DellBIOSProvider.zip" <<'PY'
import sys, zipfile, urllib.parse
src, dst = zipfile.ZipFile(sys.argv[1]), zipfile.ZipFile(sys.argv[2], "w", zipfile.ZIP_DEFLATED)
for n in src.namelist():
    nom = urllib.parse.unquote(n)
    if n.endswith("/") or nom.startswith(("_rels/", "package/", "[Content_Types]")) or nom.endswith(".nuspec"):
        continue
    dst.writestr(nom, src.read(n))
dst.close()
PY
    install -d -m 2775 -o osiris -g osiris "$DEPOT/backend/static/installers"
    install -m 644 -o osiris -g osiris "$tmp/DellBIOSProvider.zip" "$cible"
    rm -rf "$tmp"
    echo "DellBIOSProvider (2.10.2) pose pour le mot de passe BIOS des Dell, empreinte verifiee"
}

# Pose curl.exe sur le partage (rien a faire s'il y est deja, a la bonne empreinte).
# Appelee a l'installation ET a chaque mise a jour : un serveur installe avant
# 2026.12.6 ne l'a pas.
curl_windows() {
    [ "$(sha256sum /srv/data/windows/curl.exe 2>/dev/null | cut -d' ' -f1)" = "$CURL_EXE_SHA256" ] && return 0
    local tmp; tmp=$(mktemp -d)
    telecharger_verifie "$CURL_WIN_URL" "$CURL_WIN_SHA256" "$tmp/curl-win.zip"
    python3 - "$tmp/curl-win.zip" "$tmp/curl.exe" <<'PY'
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
nom = next(n for n in z.namelist() if n.endswith("/bin/curl.exe"))
open(sys.argv[2], "wb").write(z.read(nom))
PY
    [ "$(sha256sum "$tmp/curl.exe" | cut -d' ' -f1)" = "$CURL_EXE_SHA256" ] || refus "curl.exe extrait inattendu : fichier refuse"
    install -d -m 2775 -o osiris -g osiris /srv/data/windows
    install -m 644 -o osiris -g osiris "$tmp/curl.exe" /srv/data/windows/curl.exe
    rm -rf "$tmp"
    echo "curl.exe (8.21.0) pose sur le partage windows, empreinte verifiee"
}

demarrage_reseau() {
    local tmp; tmp=$(mktemp -d)
    telecharger_verifie "$IPXE_URL" "$IPXE_SHA256" "$tmp/ipxeboot.tar.gz"
    tar xzf "$tmp/ipxeboot.tar.gz" -C "$tmp" ipxeboot/x86_64/ipxe.efi
    install -m 644 "$tmp/ipxeboot/x86_64/ipxe.efi" /srv/tftp/ipxe.efi
    telecharger_verifie "$WIMBOOT_URL" "$WIMBOOT_SHA256" "$tmp/wimboot"
    install -m 644 -o osiris -g osiris "$tmp/wimboot" "$DEPOT/backend/static/wimboot"
    curl_windows
    dell_bios_provider
    rm -rf "$tmp"
    echo "ipxe.efi (iPXE v2.0.0), wimboot (v2.9.0), curl.exe (8.21.0) et DellBIOSProvider (2.10.2) en place, empreintes verifiees"
}

# Les chemins que Caddy relaie a l'API viennent du depot : une version qui ajoute
# une route doit l'ajouter aussi au Caddyfile du serveur, sinon l'ecran recoit la
# page du frontend au lieu de l'API, sans aucune erreur (constate le 07/12 :
# Reglages, « En ce moment » et l'apercu des partitions). On ne remplace QUE les
# listes « @<nom> path » : adresses, certificats et reseaux du serveur restent.
caddy_routes() {
    [ -f /etc/caddy/Caddyfile ] || return 0
    python3 - "$DEPOT/Caddyfile.example" /etc/caddy/Caddyfile > /etc/caddy/Caddyfile.nouveau <<'PY'
import re, sys
modele, actuel = open(sys.argv[1]).read(), open(sys.argv[2]).read()
motif = r"^(\s*@(backend|machines|pxe)\s+path\s+)(.*)$"
listes = {}
for m in re.finditer(motif, modele, re.M):
    listes.setdefault(m.group(2), m.group(3))
print(re.sub(motif, lambda m: m.group(1) + listes.get(m.group(2), m.group(3)), actuel, flags=re.M), end="")
PY
    if cmp -s /etc/caddy/Caddyfile.nouveau /etc/caddy/Caddyfile; then
        rm -f /etc/caddy/Caddyfile.nouveau; return 0
    fi
    caddy validate --config /etc/caddy/Caddyfile.nouveau --adapter caddyfile >/dev/null 2>&1 \
        || { caddy validate --config /etc/caddy/Caddyfile.nouveau --adapter caddyfile; rm -f /etc/caddy/Caddyfile.nouveau; return 1; }
    mv /etc/caddy/Caddyfile.nouveau /etc/caddy/Caddyfile
    systemctl reload caddy
    echo "Caddy : chemins relayes a l'API mis a jour"
}

# Le Caddyfile est derive du modele du depot : on n'y recopie pas la liste des
# routes, qui ne pourrait que diverger. On n'y change que les adresses, les
# certificats (internes tant qu'aucun n'est fourni) et les reseaux d'administration.
caddy_config() {
    [ -f /etc/caddy/Caddyfile ] && [ ! -f /etc/caddy/Caddyfile.avant-osiris ] \
        && cp -p /etc/caddy/Caddyfile /etc/caddy/Caddyfile.avant-osiris
    ADRESSE_PC=$ADRESSE_PC ADRESSE_ADMIN=$ADRESSE_ADMIN RESEAUX_ADMIN=$RESEAUX_ADMIN \
    python3 - "$DEPOT/Caddyfile.example" > /etc/caddy/Caddyfile.nouveau <<'PY'
import os, re, sys
texte = open(sys.argv[1]).read()
pc, admin = os.environ["ADRESSE_PC"], os.environ["ADRESSE_ADMIN"]
reseaux = os.environ["RESEAUX_ADMIN"]

# Decoupe en blocs de premier niveau pour retirer ceux du nom d'exemple : le nom
# d'administration, s'il y en a un, est porte par le bloc « IP » ci-dessous.
blocs, prof, debut = [], 0, 0
for i, c in enumerate(texte):
    if c == "{":
        prof += 1
    elif c == "}":
        prof -= 1
        if prof == 0:
            blocs.append(texte[debut:i + 1]); debut = i + 1
reste = texte[debut:]
garde = []
for b in blocs:
    entete = b.strip().splitlines()
    entete = next((l for l in entete if l.strip() and not l.strip().startswith("#")), "")
    if "osiris.example.local" in entete:
        continue
    garde.append(b)
texte = "".join(garde) + reste
texte = texte.replace("https://10.0.0.1", "https://" + admin)
texte = texte.replace("http://10.0.0.1", "http://" + pc)
texte = re.sub(r"tls /etc/caddy/certs/\S+ /etc/caddy/certs/\S+", "tls internal", texte)
texte = re.sub(r"not remote_ip [^\n]*", "not remote_ip " + reseaux + " 127.0.0.1/32 ::1", texte)
print("# Genere par deploy/manager/installer-manager.sh depuis Caddyfile.example\n" + texte)
PY
    caddy validate --config /etc/caddy/Caddyfile.nouveau --adapter caddyfile >/dev/null 2>&1 \
        || { caddy validate --config /etc/caddy/Caddyfile.nouveau --adapter caddyfile; refus "Caddyfile genere invalide"; }
    mv /etc/caddy/Caddyfile.nouveau /etc/caddy/Caddyfile
    systemctl enable caddy >/dev/null 2>&1
    systemctl reload-or-restart caddy
}

# manager-seul : l'adresse des PC est portee par les caches, pas par ce serveur.
# On la pose sur la boucle locale pour que l'API puisse controler ses propres
# routes (elle appelle OSIRIS_BASE_URL au demarrage) sans qu'elle soit annoncee
# sur le reseau.
adresse_locale() {
    cat > /etc/systemd/system/osiris-adresse-pc.service <<EOF
[Unit]
Description=Adresse des PC d'OSIRIS sur la boucle locale (mode manager-seul)
Before=caddy.service osiris-api.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'ip -4 addr show dev lo | grep -q " $ADRESSE_PC/" || ip addr add $ADRESSE_PC/32 dev lo'
ExecStop=-/sbin/ip addr del $ADRESSE_PC/32 dev lo

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --now osiris-adresse-pc >/dev/null 2>&1
}

# tout-en-un : meme garde-fou que pour un cache. La carte doit deja porter
# l'adresse des PC, et personne d'autre ne doit y distribuer d'adresses.
reseau_installation() {
    ip -4 addr show "$CARTE" 2>/dev/null | grep -q " $ADRESSE_PC/" \
        || refus "$CARTE ne porte pas $ADRESSE_PC : en tout-en-un, la carte d'installation doit deja avoir cette adresse"
    if ! systemctl is-active -q dnsmasq || ! grep -qs "interface=$CARTE" /etc/dnsmasq.d/osiris.conf; then
        if busybox udhcpc -i "$CARTE" -n -q -t 3 -T 2 -s /bin/true >/dev/null 2>&1; then
            refus "un serveur DHCP repond deja sur $CARTE : deux DHCP sur un reseau, c'est des postes sans adresse. Le couper, ou utiliser --mode manager-seul."
        fi
    fi
    local base=${ADRESSE_PC%.*} dernier=${ADRESSE_PC##*.} plage
    if [ "$dernier" -lt 100 ] || [ "$dernier" -gt 199 ]; then plage="$base.100,$base.199"; else plage="$base.20,$base.99"; fi
    cat > /etc/dnsmasq.d/osiris.conf <<EOF
# OSIRIS tout-en-un : DHCP et TFTP du reseau d'installation, sur $CARTE seulement.
port=0
interface=$CARTE
bind-interfaces
log-dhcp
dhcp-authoritative
dhcp-range=$plage,255.255.255.0,2h
dhcp-option=3,$PASSERELLE
dhcp-option=6,$DNS
dhcp-match=set:is_ipxe,175
dhcp-boot=tag:!is_ipxe,ipxe.efi,$ADRESSE_PC
dhcp-boot=tag:is_ipxe,http://$ADRESSE_PC/boot
enable-tftp
tftp-root=/srv/tftp
EOF
    # Les routes des tunnels VPN (option 121) repetent la route par defaut :
    # l'API doit connaitre la meme passerelle. Seule cette ligne du .env change.
    local env="$DEPOT/backend/.env"
    if grep -q '^OSIRIS_LAN_GATEWAY=' "$env"; then
        sed -i "s|^OSIRIS_LAN_GATEWAY=.*|OSIRIS_LAN_GATEWAY=$PASSERELLE|" "$env"
    else
        echo "OSIRIS_LAN_GATEWAY=$PASSERELLE" >> "$env"
    fi
    systemctl enable dnsmasq >/dev/null 2>&1
    systemctl restart dnsmasq
    [ -f /etc/samba/smb.conf ] && [ ! -f /etc/samba/smb.conf.avant-osiris ] \
        && cp -p /etc/samba/smb.conf /etc/samba/smb.conf.avant-osiris
    cat > /etc/samba/smb.conf <<EOF
# OSIRIS : les images en lecture seule, et le depot des captures en ecriture.
[global]
    server role = standalone server
    map to guest = Bad User
    interfaces = $CARTE
    bind interfaces only = yes
    disable netbios = yes
    smb ports = 445
    log file = /var/log/samba/log.%m
    # Un PC qui s'eteint en plein WinPE (batterie, bouton) laisse sa session
    # ouverte cote serveur. Le WinPE suivant reprend la meme IP et le meme port
    # source : le serveur le prend pour l'ancienne connexion et le montage echoue
    # 8 fois (constate a la repetition du 09/12). Sonder une connexion muette
    # apres 30 s, toutes les 10 s, 3 fois : une session morte tombe en ~1 min.
    socket options = TCP_NODELAY SO_KEEPALIVE TCP_KEEPIDLE=30 TCP_KEEPINTVL=10 TCP_KEEPCNT=3
    deadtime = 15

[windows]
    path = /srv/data/windows
    guest ok = yes
    read only = yes
    force user = osiris

# Seule la capture ecrit, ici ; OSIRIS range l'image dans « windows » a la fin.
[captures]
    path = /srv/data/captures
    guest ok = yes
    read only = no
    browseable = no
    force user = osiris
EOF
    systemctl enable smbd >/dev/null 2>&1
    systemctl restart smbd
}

# Les caches de site recopient chaque nuit, en lecture seule (deploy/cache).
acces_caches() {
    id osiris-cache >/dev/null 2>&1 || useradd --system --home-dir /var/lib/osiris-cache \
        --create-home --shell /bin/sh osiris-cache
    install -d -m 755 /etc/osiris
    install -m 644 "$DEPOT/deploy/cache/rsyncd-cache.conf.example" /etc/osiris/rsyncd-cache.conf
    install -d -m 700 -o osiris-cache -g osiris-cache /var/lib/osiris-cache/.ssh
}

services() {
    install -m 644 "$DEPOT/osiris-api.service" "$DEPOT/osiris-worker.service" /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable osiris-api osiris-worker >/dev/null 2>&1
    systemctl restart osiris-api osiris-worker
    local essais=0
    until curl -sf http://127.0.0.1:8000/health >/dev/null; do
        essais=$((essais + 1))
        [ $essais -ge 30 ] && refus "l'API ne repond pas apres 60 s : journalctl -u osiris-api -n 50"
        sleep 2
    done
    vert "API demarree"
}

installer() {
    lire_options "$@"
    [ "$(id -u)" = 0 ] || refus "a lancer avec sudo"
    [ "$ICI" = "$DEPOT/deploy/manager" ] || refus "le depot doit etre clone en $DEPOT (les services y sont attaches)"
    etape "Version";               version_a_installer
    etape "Paquets";               paquets
    etape "Compte de service";     compte_de_service
    etape "Python et interface";   python_et_frontend
    etape "Configuration (.env)";  fichier_env
    etape "Base de donnees";       base_de_donnees
    etape "Demarrage reseau (iPXE, wimboot)"; demarrage_reseau
    if [ "$MODE" = manager-seul ]; then
        etape "Adresse des PC (boucle locale)"; adresse_locale
    else
        etape "Reseau d'installation ($CARTE)"; reseau_installation
    fi
    etape "Acces des caches de site"; acces_caches
    etape "Services";              services
    etape "Frontal (Caddy)";       caddy_config
    etape "Sauvegarde";            sauvegarde_quotidienne
    if systemctl start osiris-backup.service; then vert "premiere sauvegarde faite et relue"
    else rouge "la premiere sauvegarde a echoue : journalctl -u osiris-backup -n 40"; fi

    etape "Ensuite"
    echo "1. Ouvrir https://$ADRESSE_ADMIN (certificat interne de Caddy : l'accepter, ou en installer un)"
    echo "2. Se connecter : $EMAIL_ADMIN / le mot de passe de /root/osiris-mot-de-passe-initial,"
    echo "   le changer aussitot, puis supprimer ce fichier"
    echo "3. Envoyer une ISO Windows : Administration > Images OS > Depuis mon poste. OSIRIS en tire WinPE et l'image"
    echo "4. Mettre la cle de chiffrement a l'abri : sudo $DEPOT/deploy/manager/installer-manager.sh cle-a-l-abri"
    echo "5. Controle complet : sudo $DEPOT/deploy/manager/installer-manager.sh verifier"
}

# Tout ce qui est dans .git appartient au proprietaire du depot (l'admin qui a
# fait le git clone). Une commande git lancee en root y laissait des fichiers a
# root (FETCH_HEAD a l'installation, index a la sauvegarde de nuit, avant
# 2026.12.6) : le « git fetch » de l'admin, puis la mise a jour, echouaient.
# Repare au debut de chaque commande qui ecrit dans le depot.
depot_a_son_proprietaire() {
    local proprio
    proprio=$(stat -c %U "$DEPOT/.git" 2>/dev/null) || return 0
    [ "$proprio" = root ] && return 0
    find "$DEPOT/.git" ! -user "$proprio" -exec chown "$proprio": {} + 2>/dev/null || true
}

# Une installation tourne sur une version publiee (etiquette), detachee de toute
# branche : c'est ce qui permet ensuite « mettre-a-jour » et « revenir ». Juste
# apres le git clone, le depot est sur la branche principale, qui porte aussi le
# travail en cours : on le place sur la derniere version publiee, ou sur celle
# demandee par --version.
version_a_installer() {
    local branche cible
    depot_a_son_proprietaire
    branche=$(en_admin git -C "$DEPOT" symbolic-ref -q --short HEAD || true)
    [ -n "$branche" ] || { echo "version $(cat "$DEPOT/VERSION" 2>/dev/null) deja choisie (depot detache)"; return; }
    # Sous le compte admin, comme toute ecriture dans .git : un fetch en root
    # laissait FETCH_HEAD a root, et le « git fetch » suivant de l'admin echouait.
    en_admin git -C "$DEPOT" fetch --quiet --tags origin || true
    cible=${VERSION_DEMANDEE:-$(en_admin git -C "$DEPOT" tag -l '20[0-9][0-9].*' | sort -V | tail -1)}
    [ -n "$cible" ] || refus "aucune version publiee trouvee dans le depot (etiquettes 20xx.xx.x)"
    en_admin git -C "$DEPOT" rev-parse -q --verify "refs/tags/$cible" >/dev/null || refus "version $cible introuvable"
    en_admin git -C "$DEPOT" -c advice.detachedHead=false checkout --quiet "$cible"
    vert "version $cible (etiquette publiee)"
}

# Sauvegarde quotidienne et repetition de restauration hebdomadaire
# (deploy/backup), posees d'office : une installation n'en avait aucune tant
# qu'on ne les installait pas a la main. Reglages propres a l'installation dans
# un fichier complementaire de systemd, regenere a chaque passage.
sauvegarde_quotidienne() {
    local exiger=1
    install -o root -g root -m 700 "$DEPOT/deploy/backup/osiris-backup.sh" /usr/local/sbin/osiris-backup.sh
    install -m 644 "$DEPOT/deploy/backup/osiris-backup.service" "$DEPOT/deploy/backup/osiris-backup.timer" \
        "$DEPOT/deploy/backup/osiris-repetition.service" "$DEPOT/deploy/backup/osiris-repetition.timer" /etc/systemd/system/
    install -d -m 700 /srv/backup
    # Le script refuse d'ecrire ailleurs que sur un volume dedie : une archive sur
    # le disque qu'elle sauvegarde disparait avec lui. Sans volume dedie, on
    # l'accepte quand meme (mieux qu'aucune sauvegarde), et on le dit.
    mountpoint -q /srv/backup || exiger=0
    for u in osiris-backup osiris-repetition; do
        install -d "/etc/systemd/system/$u.service.d"
        cat > "/etc/systemd/system/$u.service.d/installation.conf" <<EOF
# Ecrit par deploy/manager/installer-manager.sh : reglages de CETTE installation.
# TABLES_VITALES : seulement les comptes ; une installation sans hyperviseur
# (postes physiques) ferait echouer la repetition chaque semaine sur « hypervisor ».
[Service]
Environment=DEPOT=$DEPOT BASE=$(lire_env DB_NAME) DESTINATION=/srv/backup EXIGER_MONTAGE=$exiger TABLES_VITALES=user
EOF
    done
    systemctl daemon-reload
    systemctl enable --now osiris-backup.timer osiris-repetition.timer >/dev/null 2>&1
    if [ "$exiger" = 0 ]; then
        rouge "ATTENTION : /srv/backup n'est pas un volume dedie. Les sauvegardes vont sur le disque systeme et"
        rouge "disparaitraient avec lui. Monter un disque dedie sur /srv/backup (option nofail), puis relancer l'installation."
    fi
    echo "sauvegarde chaque nuit (02:30) et repetition de restauration chaque dimanche (03:30)"
}

# La cle Fernet dechiffre tous les secrets en base (jonction au domaine, BitLocker,
# LAPS, TOTP). Elle voyage avec chaque archive, sur le meme disque : la perdre avec
# lui rend la base illisible. Une personne doit la ranger AILLEURS et le confirmer.
# Le diagnostic a envoyer au support quand une panne n'est pas comprise. Il
# complete celui de l'interface (Administration > OSIRIS > Etat) par ce que l'API
# ne peut pas lire : les journaux systeme. Jamais le .env ni la base ; les secrets
# qui trainent dans un journal sont masques (meme regles que l'API).
masquer_secrets() {
    sed -E -e 's/osiris_sk_[A-Za-z0-9_-]+/osiris_sk_[masque]/g' \
           -e 's/(Bearer|Basic)[[:space:]]+[^[:space:]]+/\1 [masque]/g' \
           -e 's/([Jj][Ee][Tt][Oo][Nn]|[Tt][Oo][Kk][Ee][Nn]|[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]|[Pp][Aa][Ss][Ss][Ww][Dd]|[Ss][Ee][Cc][Rr][Ee][Tt])([[:space:]]*[=:][[:space:]]*)[^[:space:]]+/\1\2[masque]/g'
}

diagnostic() {
    [ "$(id -u)" = 0 ] || refus "a lancer avec sudo"
    local dossier archive u
    dossier=$(mktemp -d)
    archive="/root/osiris-diagnostic-$(hostname -s)-$(date +%Y%m%d-%H%M).tar.gz"
    etape "Collecte"
    { echo "version : $(version_installee)"; echo "commit  : $(git_depot rev-parse HEAD 2>/dev/null)"
      echo "date    : $(date -Is)"; uname -a; } > "$dossier/version.txt"
    verifier > "$dossier/verifier.txt" 2>&1 || true
    curl -s --max-time 10 http://127.0.0.1:8000/health > "$dossier/health.json" || true
    df -h > "$dossier/disques.txt"
    systemctl list-timers 'osiris-*' --all --no-pager > "$dossier/minuteries.txt" 2>&1 || true
    ip -br addr > "$dossier/reseau.txt" 2>&1 || true
    for u in osiris-api osiris-worker caddy dnsmasq postgresql redis-server osiris-backup osiris-repetition smbd; do
        systemctl cat "$u.service" >/dev/null 2>&1 || continue
        journalctl -u "$u" --since "-3 days" -n 2000 --no-pager -o short-iso 2>&1 \
            | masquer_secrets > "$dossier/journal-$u.txt"
    done
    tar -czf "$archive" -C "$dossier" .
    chmod 600 "$archive"
    rm -rf "$dossier"
    etape "Termine"
    vert "$archive ($(du -h "$archive" | cut -f1))"
    echo "A envoyer a votre support. Il contient les noms et adresses des machines et du serveur,"
    echo "jamais le fichier .env ni la base. Les mots de passe et jetons des journaux sont masques."
}

cle_a_l_abri() {
    [ "$(id -u)" = 0 ] || refus "a lancer avec sudo"
    [ -f "$DEPOT/backend/.env" ] || refus "OSIRIS non installe ($DEPOT/backend/.env absent)"
    etape "Cle de chiffrement d'OSIRIS"
    echo "Elle dechiffre tous les secrets gardes par OSIRIS : mots de passe de jonction au"
    echo "domaine, cles et PIN BitLocker, mots de passe administrateur local, 2FA."
    echo "Elle est dans chaque sauvegarde, MAIS sur ce serveur : si son disque est perdu,"
    echo "la cle l'est aussi. Rangez-la HORS de ce serveur (gestionnaire de mots de passe)."
    echo
    printf '  FERNET_KEY=%s\n\n' "$(lire_env FERNET_KEY)"
    local r; read -r -p "Avez-vous range cette cle hors de ce serveur ? Tapez « oui » : " r
    [ "$r" = oui ] || refus "cle non confirmee : relancer cette commande une fois la cle rangee"
    install -d -m 755 /etc/osiris
    date '+%F %T' > /etc/osiris/cle-a-l-abri; chmod 600 /etc/osiris/cle-a-l-abri
    clear 2>/dev/null || true
    vert "Merci : cle mise a l'abri le $(cat /etc/osiris/cle-a-l-abri). L'ecran a ete efface."
}

# ── Verification ────────────────────────────────────────────────────────────

verifier() {
    local ko=0 pc
    ok() { printf '  \033[32mOK\033[0m   %s\n' "$1"; }
    pb() { printf '  \033[31mKO\033[0m   %s\n       -> %s\n' "$1" "$2"; ko=$((ko + 1)); }
    [ -f "$DEPOT/backend/.env" ] || refus "OSIRIS non installe ($DEPOT/backend/.env absent)"
    pc=$(lire_env OSIRIS_IP)

    etape "Services"
    for s in postgresql redis-server osiris-api osiris-worker caddy; do
        if systemctl is-active -q "$s"; then ok "$s actif"
        else pb "$s arrete" "journalctl -u $s -n 50   puis   systemctl restart $s"; fi
    done
    if systemctl is-enabled -q dnsmasq 2>/dev/null; then
        systemctl is-active -q dnsmasq && ok "dnsmasq actif (tout-en-un)" || pb "dnsmasq arrete" "journalctl -u dnsmasq -n 30"
    fi

    etape "API"
    local sante; sante=$(curl -sf http://127.0.0.1:8000/health || true)
    if [ -z "$sante" ]; then pb "l'API ne repond pas" "journalctl -u osiris-api -n 50"
    else
        grep -q '"db":"ok"' <<<"$sante" && ok "base de donnees joignable" || pb "base de donnees en erreur" "systemctl status postgresql ; verifier DB_* dans backend/.env"
        # winpe_pc (boot.wim) : ce dont les PC ont besoin. L'ISO WinPE (champ
        # « winpe ») ne sert qu'aux VM : la page Etat en parle s'il y a des hyperviseurs.
        if grep -q '"winpe_pc":"ok"' <<<"$sante"; then ok "WinPE des PC pret"
        else pb "WinPE absent : les PC Windows ne peuvent pas s'installer" "envoyer une ISO Windows (Administration > Images OS > Depuis mon poste) : OSIRIS en tire WinPE"; fi
    fi

    etape "Ce que voient les PC (http://$pc)"
    if curl -sf --max-time 5 "http://$pc/boot" | grep -q '#!ipxe'; then ok "script de demarrage servi par Caddy"
    else pb "http://$pc/boot ne repond pas" "Caddy sert-il le bloc http://$pc ? journalctl -u caddy -n 30"; fi
    [ "$(sha256sum /srv/tftp/ipxe.efi 2>/dev/null | cut -d' ' -f1)" ] && ok "ipxe.efi present" \
        || pb "ipxe.efi absent de /srv/tftp" "relancer l'installation (etape demarrage reseau)"
    [ "$(sha256sum "$DEPOT/backend/static/wimboot" 2>/dev/null | cut -d' ' -f1)" = "$WIMBOOT_SHA256" ] && ok "wimboot verifie" \
        || pb "wimboot absent ou different" "relancer l'installation (etape demarrage reseau)"
    [ "$(sha256sum /srv/data/windows/curl.exe 2>/dev/null | cut -d' ' -f1)" = "$CURL_EXE_SHA256" ] && ok "curl.exe sur le partage (identification des PC dans WinPE)" \
        || pb "curl.exe absent ou different sur le partage windows : les PC seraient « non reconnus »" "relancer l'installation (etape demarrage reseau)"

    etape "Sauvegarde"
    local derniere age
    if systemctl is-enabled -q osiris-backup.timer 2>/dev/null && systemctl is-enabled -q osiris-repetition.timer 2>/dev/null; then
        ok "sauvegarde quotidienne et repetition hebdomadaire programmees"
    else pb "sauvegarde non programmee" "relancer l'installation (etape Sauvegarde)"; fi
    derniere=$(ls -1t /srv/backup/osiris-*.tar.zst 2>/dev/null | head -1)
    if [ -z "$derniere" ]; then pb "aucune archive dans /srv/backup" "sudo systemctl start osiris-backup ; journalctl -u osiris-backup -n 40"
    else
        age=$(( ($(date +%s) - $(stat -c %Y "$derniere")) / 3600 ))
        if [ "$age" -le 36 ]; then ok "derniere archive : il y a $age h ($(basename "$derniere"))"
        else pb "derniere archive vieille de $age h" "journalctl -u osiris-backup -n 40"; fi
    fi
    case "$(systemctl show -p Result --value osiris-repetition.service 2>/dev/null)" in
        success) if [ "$(systemctl show -p ExecMainExitTimestampMonotonic --value osiris-repetition.service)" != 0 ]; then
                     ok "derniere repetition de restauration reussie"
                 else ok "repetition de restauration pas encore passee (le dimanche)"; fi ;;
        "") ;;
        *) pb "la derniere repetition de restauration a echoue" "journalctl -u osiris-repetition -n 60" ;;
    esac
    mountpoint -q /srv/backup || printf '  \033[33m!!\033[0m   %s\n' "sauvegardes sur le disque systeme : monter un volume dedie sur /srv/backup"
    if [ -f /etc/osiris/cle-a-l-abri ]; then ok "cle de chiffrement mise a l'abri le $(cat /etc/osiris/cle-a-l-abri)"
    else pb "cle de chiffrement jamais mise a l'abri hors du serveur" "sudo $DEPOT/deploy/manager/installer-manager.sh cle-a-l-abri"; fi

    etape "Bilan"
    if [ $ko -eq 0 ]; then vert "Tout est en ordre."; else rouge "$ko point(s) a corriger, dans l'ordre ci-dessus."; fi
    [ $ko -eq 0 ]
}

# ── Mise a jour et retour arriere ───────────────────────────────────────────
#
# Une mise a jour passe d'une version publiee (etiquette 2026.12.1) a une autre :
# sauvegarde, changement de version, dependances, interface, redemarrage (la base
# se met a niveau au demarrage de l'API), controle. Si le controle echoue, le
# retour arriere est automatique : code ET base d'avant. Une migration ne se
# defait pas : revenir, c'est restaurer la base sauvegardee juste avant, dans une
# base recreee a neuf (restaurer par-dessus laisserait les tables ajoutees par la
# nouvelle version, et la mise a jour suivante echouerait sur elles).

journal_maj() { echo "$(date '+%F %T') $*" >> "$JOURNAL_MAJ"; }

# Lance une fonction dans un sous-shell ou l'arret sur erreur reste actif, et met
# son code dans RC. A appeler comme une commande ordinaire, JAMAIS dans un « if »
# ni apres « || » : bash y desactive set -e pour tout ce qui est appele, sous-shells
# compris. Une construction ratee passerait alors sans bruit, et le controle
# pourrait conclure a tort au succes (verifie : deploy/manager/README.md).
lancer() { set +e; ( set -e; "$@" ); RC=$?; set -e; }
appliquer_et_controler() { appliquer "$1"; controler "$1"; }
git_depot() { en_admin git -C "$DEPOT" "$@"; }
version_installee() { cat "$DEPOT/VERSION" 2>/dev/null | tr -d '[:space:]' || true; }
versions_publiees() { git_depot tag -l '20[0-9][0-9].*' | sort -V; }
plus_recente() { printf '%s\n%s\n' "$1" "$2" | sort -V | tail -1; }

confirmer() {
    [ "${OUI:-0}" = 1 ] && return 0
    local r; read -r -p "$1 [o/N] " r
    [[ "$r" =~ ^[oO]$ ]] || refus "abandon : rien n'a ete modifie"
}

deploiements_en_cours() {
    sudo -u postgres psql -d "$(lire_env DB_NAME)" -tAc \
        "SELECT count(*) FROM machine WHERE status = 'deploying'" 2>/dev/null | tr -d '[:space:]'
}

# Notes des versions apres $1 jusqu'a $2 incluse, lues dans la version cible.
notes_entre() {
    git_depot show "$2:NOTES-DE-VERSION.md" 2>/dev/null | awk -v depuis="## $1" '
        /^## / { if (index($0, depuis) == 1) exit; dedans = 1 }
        dedans { print }'
}

sauvegarder() {
    local version=$1 commit=$2 dossier base taille libre
    base=$(lire_env DB_NAME)
    dossier="$SAUVEGARDES/$(date +%Y%m%d-%H%M%S)-$version"
    install -d -m 700 "$SAUVEGARDES" "$dossier"
    taille=$(sudo -u postgres psql -tAc "SELECT pg_database_size('$base')" | tr -d '[:space:]')
    libre=$(( $(df --output=avail -B1 "$SAUVEGARDES" | tail -1) ))
    [ "$libre" -gt $(( taille * 2 + 1073741824 )) ] \
        || refus "place insuffisante dans $SAUVEGARDES pour sauvegarder la base ($taille octets) : rien n'a ete modifie"
    sudo -u postgres pg_dump -Fc "$base" > "$dossier/base.dump" || refus "sauvegarde de la base impossible : rien n'a ete modifie"
    cp -p "$DEPOT/backend/.env" "$dossier/env"
    [ -f /etc/caddy/Caddyfile ] && cp -p /etc/caddy/Caddyfile "$dossier/Caddyfile"
    echo "$version" > "$dossier/version"
    echo "$commit" > "$dossier/commit"
    chmod 600 "$dossier"/*
    echo "$dossier"
}

# Passe le depot sur $1 (etiquette ou commit), reinstalle, redemarre.
appliquer() {
    git_depot -c advice.detachedHead=false checkout --quiet "$1"
    python_et_frontend
    services
    caddy_routes || rouge "Caddyfile : les chemins de la version $1 ne se valident pas ; ancien Caddyfile garde"
    ( samba_sessions_mortes ) || rouge "smb.conf : detection des sessions mortes non ajoutee (voir deploy/manager/README.md)"
    ( dell_bios_provider ) || rouge "DellBIOSProvider n'a pas pu etre pose : le mot de passe BIOS des Dell ne serait pas applique."
    ( curl_windows ) || rouge "curl.exe n'a pas pu etre pose : les PC seraient « non reconnus » dans WinPE. Relancer « installer »."
    sauvegarde_quotidienne >/dev/null
}

# La version annoncee par l'API doit etre $1, et le reste doit repondre.
controler() {
    local attendue=$1 sante pc
    sante=$(curl -sf http://127.0.0.1:8000/health) || { rouge "l'API ne repond pas"; return 1; }
    python3 -c 'import json,sys; s=json.load(sys.stdin); sys.exit(0 if s.get("db")=="ok" and s.get("version")==sys.argv[1] else 1)' \
        "$attendue" <<<"$sante" || { rouge "l'API repond, mais pas comme attendu : $sante"; return 1; }
    systemctl is-active -q osiris-worker || { rouge "le worker ne tourne pas"; return 1; }
    pc=$(lire_env OSIRIS_IP)
    curl -sf --max-time 5 "http://$pc/boot" | grep -q '#!ipxe' || { rouge "http://$pc/boot ne repond plus"; return 1; }
    vert "controle reussi : version $attendue en service"
}

restaurer() {
    local dossier=$1 version commit base proprietaire
    version=$(cat "$dossier/version"); commit=$(cat "$dossier/commit")
    base=$(lire_env DB_NAME); proprietaire=$(lire_env DB_USER)
    etape "Retour a la version $version"
    # La sauvegarde est lue par root (dossier en 700) et passee a pg_restore sur
    # son entree : sous le compte postgres, il ne peut pas l'ouvrir. Et on verifie
    # qu'elle se relit AVANT de detruire la base : constate sur le banc, un dump
    # illisible decouvert apres le dropdb laissait OSIRIS sans base.
    sudo -u postgres pg_restore --list < "$dossier/base.dump" >/dev/null \
        || { rouge "sauvegarde illisible : $dossier/base.dump ; rien n'a ete modifie"; return 1; }
    systemctl stop osiris-api osiris-worker
    git_depot -c advice.detachedHead=false checkout --quiet "$commit"
    sudo -u postgres psql -q -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$base' AND pid <> pg_backend_pid()" >/dev/null
    sudo -u postgres dropdb "$base"
    sudo -u postgres createdb -O "$proprietaire" "$base"
    sudo -u postgres pg_restore --exit-on-error -d "$base" < "$dossier/base.dump"
    python_et_frontend
    services
    # Le Caddyfile d'avant la mise a jour, a l'identique (sauvegardes anciennes :
    # les chemins de la version restauree).
    if [ -f "$dossier/Caddyfile" ]; then
        # Le contenu seulement : la copie de sauvegarde est en 600 root (dossier
        # protege), et `cp -p` rendait le Caddyfile illisible par Caddy. Le
        # rechargement echouait, et Caddy ne serait plus reparti au demarrage
        # suivant (constate au retour arriere de la repetition du 09/12).
        cat "$dossier/Caddyfile" > /etc/caddy/Caddyfile && chmod 644 /etc/caddy/Caddyfile && systemctl reload caddy
    else
        caddy_routes || true
    fi
    controler "$version"
}

lire_options_maj() {
    CIBLE="" FORCER=0 OUI=0 DOSSIER=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --forcer) FORCER=1; shift ;;
            --oui)    OUI=1; shift ;;
            -*)       refus "option inconnue : $1" ;;
            *)        CIBLE=$1; DOSSIER=$1; shift ;;
        esac
    done
}

mettre_a_jour() {
    lire_options_maj "$@"
    [ "$(id -u)" = 0 ] || refus "a lancer avec sudo"
    [ -f "$DEPOT/backend/.env" ] || refus "OSIRIS non installe ($DEPOT/backend/.env absent)"
    depot_a_son_proprietaire
    local actuelle commit dossier
    actuelle=$(version_installee); commit=$(git_depot rev-parse HEAD)
    # Garde-fou : une mise a jour part d'une version publiee, jamais d'un depot de
    # developpement. Une installation est DETACHEE sur une etiquette ; un depot de
    # developpement est sur une branche, et peut se trouver pile sur une etiquette
    # le jour d'une publication : la seule etiquette ne suffit pas a les distinguer.
    local branche; branche=$(git_depot symbolic-ref -q --short HEAD || true)
    [ -z "$branche" ] \
        || refus "ce depot est sur la branche « $branche » : c'est un depot de developpement, pas une installation. Mise a jour refusee (elle y basculerait le travail en cours sur une autre version)."
    [ "$(git_depot tag --points-at HEAD -l "$actuelle")" = "$actuelle" ] \
        || refus "ce serveur n'est pas sur une version publiee (version $actuelle, commit ${commit:0:7}) : mise a jour refusee. Un depot de developpement ne se met pas a jour par cette commande."
    [ -z "$(git_depot status --porcelain --untracked-files=no)" ] \
        || refus "des fichiers d'OSIRIS ont ete modifies a la main (git -C $DEPOT status) : mise a jour refusee pour ne pas les perdre"

    etape "Versions disponibles"
    git_depot fetch --quiet --tags origin || refus "impossible de joindre le depot d'OSIRIS (git fetch) : verifier l'acces a Internet"
    [ -n "$CIBLE" ] || CIBLE=$(versions_publiees | tail -1)
    git_depot rev-parse -q --verify "refs/tags/$CIBLE" >/dev/null || refus "version $CIBLE introuvable. Versions publiees : $(versions_publiees | tr '\n' ' ')"
    if [ "$CIBLE" = "$actuelle" ]; then vert "OSIRIS est deja en version $actuelle : rien a faire."; return 0; fi
    [ "$(plus_recente "$actuelle" "$CIBLE")" = "$CIBLE" ] \
        || refus "$CIBLE est plus ancienne que la version installee ($actuelle) : pour revenir en arriere, utiliser « revenir »"
    echo "Installee : $actuelle    Cible : $CIBLE"
    etape "Ce qui change"
    notes_entre "$actuelle" "$CIBLE" | sed 's/^/  /'

    local n; n=$(deploiements_en_cours)
    if [ "${n:-0}" -gt 0 ] && [ "$FORCER" = 0 ]; then
        refus "$n deploiement(s) en cours : l'API redemarre pendant la mise a jour et ils perdraient le contact. Attendre, ou relancer avec --forcer."
    fi
    confirmer "Mettre OSIRIS a jour de $actuelle vers $CIBLE ? (sauvegarde avant, retour arriere automatique si le controle echoue)"

    etape "Sauvegarde"
    dossier=$(sauvegarder "$actuelle" "$commit")
    vert "base, .env et version de depart sauvegardes dans $dossier"
    journal_maj "debut $actuelle -> $CIBLE (sauvegarde $dossier)"

    etape "Passage en version $CIBLE"
    lancer appliquer_et_controler "$CIBLE"
    if [ "$RC" -eq 0 ]; then
        journal_maj "reussie $actuelle -> $CIBLE"
        etape "Termine"
        vert "OSIRIS est en version $CIBLE."
        echo "Sauvegarde gardee : $dossier"
        echo "Pour revenir a $actuelle : sudo $DEPOT/deploy/manager/installer-manager.sh revenir"
        ls -1dt "$SAUVEGARDES"/*/ 2>/dev/null | tail -n +$((GARDER_SAUVEGARDES + 1)) | xargs -r rm -rf
    else
        rouge "La version $CIBLE ne passe pas le controle : retour automatique a $actuelle."
        journal_maj "echec $actuelle -> $CIBLE, retour automatique"
        lancer restaurer "$dossier"
        if [ "$RC" -eq 0 ]; then
            journal_maj "retour a $actuelle reussi"
            refus "mise a jour annulee : OSIRIS est revenu en version $actuelle, base comprise. Detail de l'echec ci-dessus ; journal : $JOURNAL_MAJ"
        fi
        journal_maj "RETOUR ECHOUE vers $actuelle"
        refus "le retour automatique a echoue aussi. Sauvegarde intacte : $dossier (base.dump, env, commit). Ne rien relancer avant d'avoir lu : journalctl -u osiris-api -n 80"
    fi
}

revenir() {
    lire_options_maj "$@"
    [ "$(id -u)" = 0 ] || refus "a lancer avec sudo"
    depot_a_son_proprietaire
    local dossier=${DOSSIER:-$(ls -1dt "$SAUVEGARDES"/*/ 2>/dev/null | head -1)}
    dossier=${dossier%/}
    [ -n "$dossier" ] && [ -f "$dossier/base.dump" ] || refus "aucune sauvegarde de mise a jour dans $SAUVEGARDES"
    echo "Sauvegarde : $dossier"
    echo "Version    : $(cat "$dossier/version") (installee maintenant : $(version_installee))"
    echo "Attention : la base revient a son etat du $(stat -c %y "$dossier/base.dump" | cut -d. -f1) ; tout ce qui a ete fait depuis sera perdu."
    confirmer "Revenir a cette sauvegarde ?"
    journal_maj "retour demande vers $(cat "$dossier/version") ($dossier)"
    lancer restaurer "$dossier"
    if [ "$RC" -eq 0 ]; then
        journal_maj "retour reussi vers $(cat "$dossier/version")"
    else
        journal_maj "RETOUR ECHOUE ($dossier)"
        refus "retour echoue. Sauvegarde intacte : $dossier ; journalctl -u osiris-api -n 80"
    fi
}

case "${1:-}" in
    installer)     shift; installer "$@" ;;
    verifier)      verifier ;;
    mettre-a-jour) shift; mettre_a_jour "$@" ;;
    revenir)       shift; revenir "$@" ;;
    cle-a-l-abri)  cle_a_l_abri ;;
    diagnostic)    diagnostic ;;
    *) sed -n '5,28p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
