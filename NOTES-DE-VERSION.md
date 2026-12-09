# Notes de version d'OSIRIS

Ce fichier dit, pour chaque version, **ce qui change pour vous** : ce que vous
verrez à l'écran, ce qui marche mieux, ce qu'il faut faire après la mise à jour.

Les versions sont numérotées **année.mois.numéro** : `2026.12.1` est la première
version publiée en décembre 2026. La version installée s'affiche en haut de
l'interface, à côté de l'état de connexion, et dans `/health`.

---

## 2026.12.7 — 9 décembre 2026

### Correction

- **Revenir à la version d'avant** remettait le fichier de configuration du
  serveur web illisible pour lui : le retour se terminait en échec, et
  l'interface ne serait plus revenue au redémarrage suivant du serveur. Le
  retour arrière recopie désormais ce fichier avec les bons droits.

### Après la mise à jour

- Rien à faire.
- **Serveur en 2026.12.6 qui est revenu en arrière** avant cette version :
  `sudo chmod 644 /etc/caddy/Caddyfile && sudo systemctl reload caddy`.

---

## 2026.12.6 — 9 décembre 2026

Cette version corrige ce qu'a révélé la première installation complète d'OSIRIS
sur un serveur neuf, jusqu'au déploiement d'un vrai PC.

### Corrections importantes (serveur installé avec le script)

- **Les PC n'étaient pas reconnus par WinPE** (« machine non reconnue, déploiement
  annulé ») : l'outil qui permet à WinPE de demander à OSIRIS quelle machine il
  est (`curl.exe`) n'était posé par rien. L'installation et chaque mise à jour le
  posent désormais (version officielle, empreinte vérifiée).
- **Un PC éteint en plein WinPE** (batterie, bouton) ne pouvait plus monter le
  partage au redémarrage suivant (« échec après 8 tentatives ») : le serveur
  gardait l'ancienne connexion. Il la ferme maintenant en moins d'une minute.
- **La mise à jour échouait dès sa première commande** (« Permission denied » sur
  `git fetch`) : l'installation et la sauvegarde de nuit laissaient des fichiers
  du dépôt au compte root. Ils ne le font plus, et chaque commande répare.

### Profils et machines : des réglages par défaut qui ne piègent plus

- **Nouveau profil** : « Joindre le domaine » n'est plus cochée d'office, et le
  domaine n'est plus pré-rempli avec un exemple (« entreprise.local »). Un
  profil qui demande la jonction sans domaine, compte et mot de passe (ou sans
  fiche Domaine AD) est refusé à l'enregistrement, avec ce qu'il faut faire.
- **Nouvelle machine** : « Superviser avec Zabbix » n'est cochée d'office, et
  proposée, que si un collecteur Zabbix existe pour cette machine.

### Ce qui n'existait que sur le serveur d'origine

- **Pilotes réseau de WinPE** (Administration → Drivers) : si un PC s'arrête
  dans WinPE sur « pas de réseau », on y envoie le pilote réseau de sa carte
  (le .zip du constructeur, ou ses fichiers .inf/.sys/.cat). Il sert dès le
  démarrage suivant. Jusqu'ici, il fallait le déposer sur le serveur en SSH.
- **Mot de passe BIOS des Dell** : le module Dell dont il a besoin est posé par
  l'installation et la mise à jour (version officielle, empreinte vérifiée).
- **Tunnels VPN** : l'onglet dit quand ils ne sont pas installés sur le
  serveur, au lieu de laisser créer un tunnel qui échouera.

### Envoi de l'ISO pour les connexions lentes

- L'ISO part **en morceaux** : une coupure ne coûte que le morceau en cours,
  renvoyé tout seul. Si l'onglet est fermé, OSIRIS garde ce qu'il a reçu :
  rechoisir le même fichier reprend où l'envoi s'était arrêté.
- **On peut changer d'onglet dans OSIRIS pendant l'envoi** : l'en-tête en montre
  l'avancement.
- Un fichier que le navigateur ne peut pas lire (fichier appartenant à un autre
  utilisateur du poste) est signalé clairement, au lieu d'une « erreur réseau ».
- **Supprimer une image supprime aussi son ISO** sur le serveur.

### Page État plus juste

- « WinPE » regarde désormais ce dont les PC ont besoin. L'ISO WinPE, qui ne sert
  qu'aux VM, n'est vérifiée que si des hyperviseurs sont déclarés : un serveur
  sans hyperviseur n'affiche plus une alerte rouge permanente et fausse.
- Nouveau contrôle : `curl.exe` présent sur le partage.
- En thème clair, les messages orange et rouges sont lisibles.

### Après la mise à jour

- **Depuis la 2026.12.5 ou avant** : suivre une fois la procédure de
  `deploy/manager/README.md`, section « Mettre à jour » (première ligne :
  rendre le dépôt à son propriétaire).
- Ouvrir la page État : tout doit être vert, sauf la clé de chiffrement si elle
  n'a jamais été mise à l'abri.

---

## 2026.12.5 — 9 décembre 2026

### Envoyer l'ISO de Windows depuis son poste

- **Administration → Images OS → Depuis mon poste → Choisir une ISO…** :
  l'ISO téléchargée chez Microsoft s'envoie directement à OSIRIS. Jusqu'ici, il
  fallait une adresse web ou copier le fichier sur le serveur à la main.
- Le nom, la version et le système sont proposés d'après le nom du fichier.
- Une barre montre l'avancement et le temps restant ; l'envoi peut être annulé.
  Fermer l'onglet pendant l'envoi l'interrompt, après confirmation du navigateur.
- OSIRIS vérifie la place sur le disque **avant** de commencer, et que le fichier
  est bien une image ISO. Un envoi interrompu ne laisse aucun fichier derrière lui.
- L'ajout par adresse web reste possible (« Depuis une adresse web »).

### Retouche

- L'icône « Mon compte » (mot de passe, double authentification, clés d'API),
  en haut à droite, est désormais une roue dentée reconnaissable.

### Après la mise à jour

- **Depuis la 2026.12.3**, lancer une fois le script de la nouvelle version (voir
  `deploy/manager/README.md`, section « Mettre à jour ») : celui de la
  2026.12.3 ne recopie pas les nouvelles adresses de l'interface.
- Sinon, rien à faire.

---

## 2026.12.4 — 7 décembre 2026

### Réglages du serveur dans l'interface

- **Administration → OSIRIS → Réglages** : l'adresse de Zabbix et son jeton,
  le serveur GLPI et l'adresse HTTPS d'OSIRIS se saisissent à l'écran, sans
  toucher au fichier `backend/.env`. Une valeur saisie ici remplace celle du
  fichier ; « Revenir au fichier .env » annule la saisie.
- Un bouton **Tester** contrôle chaque réglage avant de l'enregistrer : Zabbix
  joignable, jeton accepté, groupe et modèles présents ; GLPI joignable ;
  certificat HTTPS valide pour cette adresse.
- Les secrets (le jeton Zabbix) ne sont jamais réaffichés : un champ vide veut
  dire « garder l'actuel ».
- Changer l'adresse HTTPS demande une confirmation : les gabarits Linux déjà
  scellés gardent l'ancienne tant qu'ils ne sont pas rescellés.

### État d'OSIRIS

- **Administration → OSIRIS → État** : le serveur se contrôle lui-même
  (services, déploiement, sauvegardes, disques, certificat, intégrations). Ce
  qui demande une action vient en tête, avec la commande à lancer.
- Un **voyant dans l'en-tête**, visible de tous, s'allume quand un point est à
  vérifier ou en échec. Un clic mène à la page État (administrateurs).
- **Exporter un diagnostic** : un fichier à envoyer au support, avec l'état, les
  réglages (jamais les secrets) et le journal des machines en échec. Pour y
  joindre les journaux système :
  `sudo /opt/osiris/deploy/manager/installer-manager.sh diagnostic`.

### Sauvegardes posées d'office

- L'installation met en place la **sauvegarde de chaque nuit** et la
  **répétition de restauration de chaque semaine**, et fait une première
  sauvegarde. La mise à jour les remet à niveau.
- La clé de chiffrement voyage avec chaque sauvegarde, sur le même disque. La
  commande `… installer-manager.sh cle-a-l-abri` l'affiche une fois pour la
  ranger ailleurs (gestionnaire de mots de passe). Tant que ce n'est pas fait,
  `verifier` et la page État le signalent.

### Corrections

- L'écran **En ce moment** et l'aperçu du partitionnement d'une VM restaient
  vides : leurs adresses n'étaient pas transmises à l'API. La mise à jour
  recopie désormais ces adresses dans la configuration du serveur web.
- Actualiser la page ne ramène plus à la liste des machines : l'onglet ouvert
  est gardé dans l'adresse.

### Après la mise à jour

- **Depuis la 2026.12.3**, lancer une fois le script de la 2026.12.4 (voir
  `deploy/manager/README.md`, section « Mettre à jour ») : celui de la
  2026.12.3 ne recopie pas les nouvelles adresses, et les écrans Réglages et
  État resteraient vides.
- Mettre la clé de chiffrement à l'abri si ce n'est pas déjà fait
  (`cle-a-l-abri`).
- Ouvrir la page État : tout ce qui reste à faire y est listé.

---

## 2026.12.3 — 4 décembre 2026

### Pour l'administrateur du serveur

- **Mettre OSIRIS à jour en une commande**, avec retour arrière automatique :
  `sudo /opt/osiris/deploy/manager/installer-manager.sh mettre-a-jour`.
  La commande montre ce qui change, sauvegarde la base, passe à la nouvelle
  version et la contrôle ; si le contrôle échoue, OSIRIS revient tout seul à la
  version d'avant, base comprise.
- **Revenir à la version d'avant** : `… installer-manager.sh revenir`. Attention :
  tout ce qui a été fait dans OSIRIS depuis la mise à jour est alors perdu (la
  commande le rappelle avant de demander confirmation).
- Une nouvelle installation se place d'elle-même sur la dernière version publiée.

Le détail est dans `deploy/manager/README.md`, section « Mettre à jour ».

### Après la mise à jour

Rien à faire. Pour un serveur installé avant cette version, la première mise à
jour se lance avec le script de cette version (voir le README).

---

## 2026.12.2 — 4 décembre 2026

### Correction

- La confirmation de redéploiement pouvait annoncer une machine « installée il
  y a 42 jours » au lieu de 43 quand un changement d'heure tombait entre la date
  d'installation et aujourd'hui. Les jours sont désormais comptés sur le
  calendrier.

### Après la mise à jour

Rien à faire.

---

## 2026.12.1 — 4 décembre 2026

Première version numérotée. Elle rassemble le travail des dernières semaines.

### Une interface plus lisible

- **Liste des machines** : une seule information d'état par ligne (« Déployée »,
  « À vérifier », « En cours », « Échec »), avec en dessous ce qui ne va pas, en
  clair. Deux fois plus de machines à l'écran sur un ordinateur portable.
- **Filtres** : des puces de comptage cliquables (Toutes, À traiter, En cours,
  Échecs, En attente, Déployées) ; les filtres plus rares sont derrière « Plus de
  filtres ».
- **Actions d'une ligne** : un clic sur la ligne ouvre la fiche ; Modifier et
  Copier restent à portée de main ; les autres actions, nommées, sont dans le menu
  « ⋯ » et au clic droit.
- **Fiche d'une machine** : l'état et les actions en tête, le détail de chaque
  contrôle de fin d'installation en échec, et une fiche d'information complète
  (adresse, OU, matériel, utilisateur). Le journal et l'historique sont en bas.
- **En ce moment** (ancien tableau de bord) : les déploiements en cours avec leur
  étape, ce qui vient de se terminer, ce qui attend.
- **Profils** : un seul formulaire pour créer et modifier, chaque champ avec son
  libellé ; chaque profil dit combien de machines l'utilisent.
- Statuts et textes en français, avec leurs accents ; l'interface vous vouvoie.

### Pour aller plus vite

- **Copier une fiche** pour déployer le même modèle à la chaîne : il ne reste qu'à
  saisir l'adresse MAC et le numéro de série ; le nom suivant est proposé.
- **Le formulaire garde votre saisie** si vous le fermez par erreur ; un bouton
  « Vider le formulaire » l'efface.
- **Remplacer le matériel** d'une fiche, **corriger l'adressage déclaré** d'une VM,
  **déclarer un déploiement terminé ou en échec** : tout se fait depuis la fiche,
  sans intervention en base.

### Plus sûr

- Redéployer demande une confirmation qui nomme la machine, son client et depuis
  quand elle est en service.
- Les boutons qui effacent sont en rouge.
- Le mot de passe administrateur local (LAPS) n'est plus perdu si le réseau se
  coupe pendant l'installation ; un échec de cette étape est signalé sur la fiche,
  et le poste ne s'ouvre plus tout seul sur le compte de déploiement.
- Pendant l'installation de Windows, l'écran de progression ne laisse plus
  d'accès à la session administrateur (touche Windows, menu Démarrer).

### Postes Ubuntu

- Installation des postes physiques avec bureau, disque chiffré (puce TPM et code
  PIN), antivirus, pare-feu fermé, mot de passe administrateur unique, et droits
  d'administration réservés à un groupe de l'annuaire.

### Après la mise à jour

Rien à faire : la base de données se met à niveau toute seule au redémarrage.
