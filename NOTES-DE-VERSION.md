# Notes de version d'OSIRIS

Ce fichier dit, pour chaque version, **ce qui change pour vous** : ce que vous
verrez à l'écran, ce qui marche mieux, ce qu'il faut faire après la mise à jour.

Les versions sont numérotées **année.mois.numéro** : `2026.12.1` est la première
version publiée en décembre 2026. La version installée s'affiche en haut de
l'interface, à côté de l'état de connexion, et dans `/health`.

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
