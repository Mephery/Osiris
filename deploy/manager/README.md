# Installer OSIRIS (le manager)

`installer-manager.sh` installe OSIRIS sur un **Debian 12 neuf**, en une commande,
puis le contrôle. Il a été écrit après une répétition sur une machine vierge
(28/10/2026) : en suivant le README à la lettre, l'installation n'aboutissait pas
(versions de dépendances non figées, modèles de configuration contradictoires,
binaires de démarrage réseau introuvables). Le script fige ce qui marche.

## Deux façons de l'installer

| Mode | Pour qui | Ce que fait ce serveur |
|---|---|---|
| `manager-seul` (défaut) | plusieurs sites, chacun avec un **cache** (`deploy/cache`) | interface, API, base, et les fichiers que les caches recopient la nuit. Pas de DHCP : ce sont les caches qui accueillent les PC. |
| `tout-en-un` | un seul site, PC sur le même réseau qu'OSIRIS | tout ce qui précède, plus le DHCP, le TFTP et le partage des images sur la carte d'installation |

État des essais : `manager-seul` installé sur une VM Debian 12 vierge (28/10/2026),
relancé, contrôlé, interface et connexion vérifiées. `tout-en-un` installé sur une
VM Debian 12 vierge à deux cartes (29/10/2026) : un PC de test y a reçu son
adresse, sa passerelle et ses DNS, iPXE en TFTP et le script de démarrage ; le
partage `windows` refuse l'écriture, `captures` l'accepte. Un déploiement complet
dans ce mode reste à faire (il faut une ISO Windows sur le serveur).

## Installation

```bash
sudo apt install git
sudo install -d -o "$USER" /opt/osiris
git clone https://github.com/Mephery/Osiris.git /opt/osiris
sudo /opt/osiris/deploy/manager/installer-manager.sh installer \
    --adresse-pc <OSIRIS_IP> --adresse-admin <adresse ou nom de ce serveur>
```

- `--adresse-pc` : l'adresse à laquelle **les PC** joignent OSIRIS. En
  `manager-seul`, ce sont les caches de site qui la portent ; ce serveur la pose
  seulement sur sa boucle locale, pour contrôler ses propres routes.
- `--adresse-admin` : l'adresse de l'interface pour les administrateurs (HTTPS,
  certificat interne de Caddy tant qu'aucun n'est fourni).
- `--reseaux-admin 10.0.0.0/8,…` : réseaux autorisés sur l'interface. Par défaut,
  les plages privées. Ailleurs, l'interface répond 403 **en affichant l'adresse
  vue**, pour savoir quoi ajouter.
- `tout-en-un` : `--mode tout-en-un --carte-installation <if> --passerelle <routeur>
  --dns <DNS du domaine>`. La carte doit déjà porter l'adresse des PC. Le script
  refuse s'il trouve un autre serveur DHCP sur cette carte. La passerelle et les
  DNS sont obligatoires : WinPE s'en passe, mais sans eux, Windows installé ne
  joint ni le domaine ni Windows Update, et l'échec n'apparaît qu'au premier
  démarrage.

Le mot de passe du compte administrateur initial est dans
`/root/osiris-mot-de-passe-initial` : le changer à la première connexion (roue
dentée en haut à droite, « Mon compte »), puis supprimer ce fichier.

Ensuite, envoyer l'ISO de Windows depuis le poste de l'administrateur :
**Administration > Images OS > Depuis mon poste > Choisir une ISO…**. Le nom, la
version et le système se remplissent d'après le nom du fichier. L'ISO est écrite
dans `/srv/data/isos` ; OSIRIS en tire WinPE et l'image à déployer, sans l'ADK de
Microsoft. Garder l'onglet ouvert pendant l'envoi : le fermer l'interrompt, et
rien n'est gardé. Il faut sur le disque environ deux fois la taille de l'ISO
(l'ISO, puis ce qu'on en extrait) : OSIRIS refuse l'envoi d'avance sinon.

### Si un PC reste sur « pas de réseau » dans WinPE

WinPE ne connaît pas toutes les cartes réseau. Télécharger le pilote réseau du
modèle chez le constructeur (Windows 10/11, 64 bits), l'extraire, puis l'envoyer
dans **Administration > Drivers > Pilotes réseau de WinPE** (le .zip, ou les
fichiers .inf, .sys et .cat). Il sert dès le démarrage PXE suivant, pour tous les
PC ; rien à reconstruire.

## Relancer, contrôler

Le script peut être relancé, pour changer une option ou réparer. Il **ne
régénère jamais** `backend/.env` : ce fichier porte la clé qui déchiffre les mots
de passe en base (jonction au domaine, BitLocker, TOTP). La perdre les rendrait
illisibles.

```bash
sudo /opt/osiris/deploy/manager/installer-manager.sh verifier
```

contrôle les services, la base, WinPE, et ce que voient les PC (script de
démarrage servi par Caddy, `ipxe.efi`, `wimboot`).

Les mêmes contrôles se lisent sans SSH dans l'interface : **Administration >
OSIRIS > État**. Un voyant dans l'en-tête signale à tous les utilisateurs qu'un
point est à corriger, et le bouton « Exporter un diagnostic » produit un fichier
à envoyer au support (état, réglages sans les secrets, journal des machines en
échec).

L'interface ne lit pas les journaux système. Pour les joindre :

```bash
sudo /opt/osiris/deploy/manager/installer-manager.sh diagnostic
```

crée `/root/osiris-diagnostic-<serveur>-<date>.tar.gz` (lisible par root seul) :
résultat de `verifier`, `/health`, disques, minuteries, adresses, et trois jours
de journaux des services d'OSIRIS. Jamais le `.env` ni la base ; les mots de
passe et jetons qui traîneraient dans un journal sont masqués.

## Sauvegarde et clé de chiffrement

L'installation pose d'office la sauvegarde de `deploy/backup` : une archive
chaque nuit à 02:30 (base, `.env`, configuration), relue aussitôt, et une
**répétition de restauration** chaque dimanche à 03:30, qui restaure pour de vrai
dans une base jetable. Une première sauvegarde est faite à la fin de
l'installation. Les réglages propres à l'installation sont dans
`/etc/systemd/system/osiris-backup.service.d/installation.conf`.

- **Volume dédié** : les archives vont dans `/srv/backup`. Si ce n'est pas un
  disque à part, elles sont quand même faites, mais sur le disque système, et
  disparaîtraient avec lui : l'installation et `verifier` le signalent. Monter un
  disque dédié sur `/srv/backup` (option `nofail`), puis relancer l'installation.
- **La clé de chiffrement** (`FERNET_KEY`) déchiffre tous les secrets gardés par
  OSIRIS. Elle est dans chaque archive, donc sur ce serveur : la ranger aussi
  AILLEURS, une fois, avec :

  ```bash
  sudo /opt/osiris/deploy/manager/installer-manager.sh cle-a-l-abri
  ```

  La commande l'affiche, demande de taper « oui » une fois la clé rangée (dans un
  gestionnaire de mots de passe), puis efface l'écran. `verifier` compte la clé
  comme un point à corriger tant que ce n'est pas fait.

## Mettre à jour, revenir en arrière

Une installation tourne sur une **version publiée** (étiquette `2026.12.1`, voir
`NOTES-DE-VERSION.md`) : l'installeur s'y place tout seul après le `git clone`
(la dernière publiée, ou `--version 2026.12.1`).

```bash
sudo /opt/osiris/deploy/manager/installer-manager.sh mettre-a-jour            # vers la dernière publiée
sudo /opt/osiris/deploy/manager/installer-manager.sh mettre-a-jour 2026.12.2  # vers une version précise
sudo /opt/osiris/deploy/manager/installer-manager.sh revenir                  # retour à la dernière sauvegarde
```

`mettre-a-jour` :

1. refuse si des fichiers d'OSIRIS ont été modifiés à la main, si la version
   demandée est plus ancienne (c'est le rôle de `revenir`), si le dépôt est sur
   une branche (dépôt de développement, pas une installation), ou si un
   déploiement est en cours (sauf `--forcer`) ;
2. affiche ce qui change (notes des versions concernées) et demande confirmation
   (`--oui` pour ne pas la demander) ;
3. sauvegarde la base, `backend/.env` et la version de départ dans
   `/var/backups/osiris/<date>-<version>/` (les 5 dernières sont gardées) ;
4. passe à la version, réinstalle les dépendances figées, reconstruit
   l'interface, redémarre ; la base se met à niveau au démarrage de l'API ;
   recopie dans `/etc/caddy/Caddyfile` les chemins relayés à l'API (ceux de
   `Caddyfile.example`) et remet à niveau les sauvegardes nocturnes ;
5. contrôle : API saine, base joignable, version annoncée = version demandée,
   worker actif, script de démarrage des PC servi. **Si le contrôle échoue, le
   retour est automatique** : code et base d'avant.

`revenir` restaure le code ET la base de la sauvegarde : tout ce qui a été fait
dans OSIRIS depuis la mise à jour est perdu (la commande le dit avant de
demander confirmation). La base est recréée à neuf avant restauration : restaurer
par-dessus laisserait les tables ajoutées par la version plus récente, et la mise
à jour suivante échouerait sur elles.

Tout est consigné dans `/var/log/osiris-mises-a-jour.log`.

**Retour arrière depuis 2026.12.4 à 2026.12.6** : il finissait sur « Job for
caddy.service failed » (Caddyfile restauré illisible). Code et base sont bien
revenus ; réparer avec `sudo chmod 644 /etc/caddy/Caddyfile && sudo systemctl
reload caddy`. Corrigé en 2026.12.7.

**Serveur en 2026.12.3 ou plus ancien** : la mise à jour tourne avec le script
de la version *installée*. Celui de la 2026.12.3 ne recopie ni les chemins Caddy
ni les sauvegardes nocturnes : la mise à jour réussirait, mais les écrans
Réglages et État resteraient vides. Celui d'avant la 2026.12.3 ne connaît pas
`mettre-a-jour`. Dans les deux cas, lancer **une fois** le script de la version
visée :

```bash
sudo chown -R "$(stat -c %U /opt/osiris/.git)": /opt/osiris/.git
git -C /opt/osiris fetch --tags
git -C /opt/osiris show 2026.12.6:deploy/manager/installer-manager.sh > /tmp/maj-osiris.sh
sudo bash /tmp/maj-osiris.sh mettre-a-jour 2026.12.6
```

La première ligne rend au propriétaire du dépôt les fichiers que l'installation
et la sauvegarde de nuit y laissaient à root avant 2026.12.6 (sans elle, le
`git fetch` échoue sur « Permission denied »). Le script de 2026.12.6 et des
suivantes le fait lui-même.

Les mises à jour suivantes se font avec la commande habituelle.

Non couvert pour l'instant : un changement de la configuration réseau entre deux
versions (DHCP, TFTP, partage) n'est pas appliqué par la mise à jour (relancer
`installer` avec les mêmes options l'applique).

## D'où viennent iPXE et wimboot

Ni l'un ni l'autre n'est dans le dépôt. Le script les télécharge aux sources
officielles, en **version figée**, et refuse tout fichier dont l'empreinte SHA-256
diffère de celle inscrite dans le script :

| Fichier | Version | Source | Licence |
|---|---|---|---|
| `/srv/tftp/ipxe.efi` | iPXE v2.0.0 (`x86_64/ipxe.efi` de `ipxeboot.tar.gz`) | github.com/ipxe/ipxe | GPL-2.0 (ou ultérieure) |
| `backend/static/wimboot` | wimboot v2.9.0 | github.com/ipxe/wimboot | GPL-2.0 (ou ultérieure) |

Changer de version : mettre à jour l'URL **et** l'empreinte dans le script, après
un essai sur le banc (`deploy/banc-test`) jusqu'au chargement de WinPE.

⚠️ Ce `ipxe.efi` n'est pas signé pour **Secure Boot**. Un PC où Secure Boot est
actif refusera de le démarrer : le désactiver, ou passer aux variantes signées
publiées par iPXE (non éprouvées avec OSIRIS).
