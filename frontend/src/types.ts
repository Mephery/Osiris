// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.

export interface AuthState {
  token: string;
  email: string;
  role: string;
}

export interface Organization {
  id: number;
  name: string;
  slug: string;
  webhook_url: string;
  /** Adresse du serveur/proxy Zabbix de l'organisation. Vide = pas de supervision. */
  zabbix_server: string;
  /** Préfixe MAC imposé par le client, 4 octets hexa sans séparateur (ex: "02aabbcc").
   *  Vide = on ne réécrit pas la MAC des machines. */
  mac_prefix: string;
  /** Le mot de passe BIOS n'est jamais renvoyé en clair : on sait seulement s'il existe. */
  has_bios_password: boolean;
  /** Licence WithSecure du client. La clé n'est jamais renvoyée en clair : on sait
   *  si elle existe et on voit ses 4 derniers caractères, pour la reconnaître. */
  has_withsecure_voucher: boolean;
  withsecure_voucher_fin: string;
  withsecure_profile_id: string;
  /** ID d'affectation TeamViewer du client : jamais renvoyé en clair, comme la
   *  clé WithSecure. Défini = ses postes s'inscrivent seuls dans son compte TeamViewer. */
  has_teamviewer_assignment: boolean;
  teamviewer_assignment_fin: string;
  /** Étiquette GLPI du client (ex. « pleiade ») : l'agent GLPI, posé d'office
   *  sur chaque poste, l'envoie et GLPI range la machine dans l'entité qui porte
   *  la même. Vide = entité par défaut de GLPI. */
  glpi_tag: string;
}

/** Corps d'un PATCH d'organisation. `bios_password` est en ÉCRITURE SEULE : il
 *  s'envoie mais ne fait pas partie d'`Organization`, que l'API ne renvoie jamais
 *  avec le secret en clair. Champ absent = valeur en base conservée. */
export type OrganizationPatch = Partial<Omit<Organization,
  'has_bios_password' | 'has_withsecure_voucher' | 'withsecure_voucher_fin' |
  'has_teamviewer_assignment' | 'teamviewer_assignment_fin'>> & {
  bios_password?: string;
  withsecure_voucher?: string;
  teamviewer_assignment?: string;
};

export interface DomainConfig {
  id: number;
  organization_id: number;
  name: string;
  domain: string;
  join_user: string;
  default_ou: string;
  wifi_ssid: string;
  has_wifi_password: boolean;
  linux_sudo_group: string;
  linux_docker_group: string;
}

export interface SmokeTest {
  name: string;
  ok: boolean;
  detail?: string;
}

export interface ApiKey {
  id: number;
  name: string;
  prefix: string;
  created_at: string;
  last_used_at: string | null;
}

export interface VpnTunnel {
  id: number;
  organization_id: number;
  name: string;
  slug: string;
  has_config: boolean;
  remote_dns: string;
  route_cidr: string;
  vpn_username: string;
  has_password: boolean;
  requires_totp: boolean;
  enabled: boolean;
  status: string;
  last_applied_at: string | null;
  expires_at: string | null;
  closed_at: string | null;
  close_reason: '' | 'expiree' | 'inactif' | 'manuel' | 'hors_osiris';
  inactivite_min: number;
  durees_heures: number[];
}

/** État d'un cache de site, calculé par OSIRIS (cf. backend/sites.py). */
export type CodeEtatSite = 'jamais' | 'inachevee' | 'echec' | 'en_retard' | 'images_differentes' | 'a_jour';

export interface EcartImage {
  nom: string;
  probleme: string;
  /** Image modifiée après la dernière copie : la copie de cette nuit l'apportera. */
  attendue_cette_nuit: boolean;
}

export interface Site {
  id: number;
  nom: string;
  cree_le: string;
  rapport_le: string | null;
  copie_reussie_le: string | null;
  erreur: string;
  duree_s: number;
  octets_recus: number;
  etat: { code: CodeEtatSite; message: string; ecarts: EcartImage[] };
  /** Présent UNE fois : dans la réponse de création ou de renouvellement. */
  jeton?: string;
}

export interface WimFile {
  name: string;
  size_mb: number;
  modified_at: string;
  is_golden: boolean;
}

export interface Machine {
  id?: number;
  mac: string;
  /** MAC de l'adaptateur USB-Ethernet utilisé pour CE déploiement. Facultative, et
   *  oubliée automatiquement par OSIRIS en fin de déploiement (le dongle redevient
   *  réutilisable sur une autre machine). Chaîne vide = libérer explicitement. */
  deploy_mac?: string | null;
  client: string;
  os: string;
  hostname: string;
  ou: string;
  status?: string;
  deployed_at?: string | null;
  organization_id?: number | null;
  profile_id?: number | null;
  driver_pack_id?: number | null;
  dism_progress?: number;
  hw_serial?: string;
  hw_model?: string;
  hw_ram_gb?: number;
  hw_disk_gb?: number;
  hw_disk_type?: string;
  hw_cpu?: string;
  has_bitlocker?: boolean;
  has_laps?: boolean;
  /** Linux : compte qui porte le mot de passe conservé (root, ou le compte du
   *  profil quand le site autorise le SSH par mot de passe). */
  compte_mdp?: string;
  /** Compte de la personne de cette VM, tel que la fiche le recréerait à un
   *  redéploiement (sans la clé). null = aucun. */
  compte_vm?: { nom: string; sudo: boolean } | null;
  user_name?: string;
  user_email?: string;
  /** Installer l'agent Zabbix au premier démarrage (sans effet si l'organisation
   *  n'a pas de collecteur renseigné). Activé par défaut. */
  supervised?: boolean;
  /** Adressage IP fixe appliqué par cloud-init. Vide = DHCP. */
  ip_cidr?: string;
  gateway?: string;
  dns_servers?: string;
  notes?: string;
  smoke_status?: string;
  smoke_results?: string;
  laps_rotated_at?: string | null;
  hypervisor_id?: number | null;
  /** Noms des smoke tests en échec au dernier déploiement. */
  tests_en_echec?: string[];
  /** Dernière ligne du journal, renvoyée seulement pour une machine « déployée »
   *  sans smoke tests : là où son premier démarrage s'est arrêté. */
  derniere_ligne?: string | null;
  /** Depuis quand la machine est dans son statut (ISO) : dernier évènement, ou création. */
  statut_depuis?: string | null;
  /** Souci « À traiter » qu'un opérateur a vu (cf. `resteATraiter`). */
  acquittement?: Acquittement | null;
  proxmox_vm_id?: number;
  proxmox_node?: string;
}

export interface Acquittement {
  /** La raison telle que la liste l'affichait au moment de l'acquittement. */
  raison: string;
  note: string;
  par: string;
  le: string | null;
}

export interface DriverPack {
  id: number;
  vendor: string;
  model: string;
  os_code: string;
  size_mb: number;
  status: string;
  local_path: string;
  error: string;
  hw_ids: string;
  download_url: string;
  /** Injecter hors-ligne seulement les pilotes réseau (pack complet qui fige sysprep). */
  network_only: boolean;
  catalog_updated: string;
}

export interface Profile {
  id: number;
  name: string;
  os: string;
  /** Machines qui suivent ce profil, comptées par l'API sur tout le parc. */
  nb_machines?: number;
  locale: string;
  keyboard: string;
  timezone: string;
  default_user: string;
  extra_packages: string;
  join_domain: boolean;
  domain: string;
  domain_join_user: string;
  domain_join_password: string;
  win_image: string;
  win_index: number;
  enable_bitlocker: boolean;
  bitlocker_pin: boolean;
  network_drives: string;
  printers: string;
  post_script: string;
  tv_suffix: string;
  app_ids: string;
  laps_rotation_days: number;
  /** Fiche Domaine AD liée (null = domaine et compte saisis dans le profil). */
  domain_config_id?: number | null;
  machine_type: string;
  ssh_authorized_keys: string;
  ntp_servers: string;
  apt_mirror: string;
  apt_proxy: string;
  /** Politique WithSecure (ex. Direction) à la place de celle de l'organisation.
   *  Vide = celle de l'organisation. La clé vient toujours de l'organisation. */
  withsecure_profile_id?: string;
  /** Étiquette GLPI à la place de celle de l'organisation (un domaine, deux
   *  entités GLPI : Orion). Vide = celle de l'organisation. */
  glpi_tag?: string;
  /** Gabarit matériel des VM créées avec ce profil (valeurs par défaut du formulaire). */
  vm_vcpus: number;
  vm_ram_mb: number;
  vm_disk_gb: number;
  /** Second disque monté sur /data. 0 = pas de disque de données. */
  vm_data_disk_gb: number;
  /** Linux : poser un mot de passe root aléatoire, stocké chiffré côté OSIRIS. */
  set_root_password: boolean;
  /** Ce que le profil fera vraiment, calculé par le serveur sur les mêmes
   *  conditions que les scripts de premier démarrage. Absent d'un profil en
   *  cours de saisie, qui n'a pas encore été enregistré. */
  resume?: ResumeProfil;
}

export interface LigneResume {
  sujet: string;
  texte: string;
  ton: 'ok' | 'attention' | 'neutre';
}

export interface ResumeProfil {
  lignes: LigneResume[];
  /** Non vide quand le profil ne laisse AUCUN moyen d'entrer dans la machine. */
  alerte: string;
}

export interface Application {
  id: number;
  name: string;
  winget_id: string;
  apt_package: string;
  category: string;
  icon: string;
  install_type?: string;
  installer_file?: string;
  installer_config_file?: string;
  /** Arguments silencieux de l'installeur dédié (MSI/EXE). */
  install_args?: string;
  /** Nom cherché dans « Programmes et fonctionnalités » au contrôle de fin. */
  detect_name?: string;
  /** Script bash exécuté après l'apt-get install de ce paquet, au premier démarrage. */
  linux_post_install?: string;
  /** Source Linux : apt | depot | deb | snap | utilisateur. */
  linux_source?: string;
  linux_repo?: string;
  linux_repo_key?: string;
  snap_classic?: boolean;
  linux_user_script?: string;
  /** Licence fournie par l'organisation de la machine (WithSecure). */
  licence_org?: boolean;
}

export interface DeploymentEvent {
  id: number;
  timestamp: string;
  status: string;
  os: string;
  profile_name: string;
  hostname: string;
}

export interface Hypervisor {
  id: number;
  name: string;
  type: string;
  url: string;
  token_id: string;
  token_secret: string;
  tls_verify: boolean;
  /** Une autorité de certification est-elle renseignée pour cet hyperviseur ? */
  ca_present: boolean;
  /** De quoi relire l'autorité collée sans afficher tout le PEM. */
  ca_resume: { autorite?: string; expire_le?: string; erreur?: string };
  /** Pool Proxmox d'accueil des VM créées par OSIRIS. Vide = pas de pool.
   *  Permet de n'attribuer au jeton que des droits sur `/pool/<pool>` au lieu de `/`,
   *  et donc de faire refuser par l'hyperviseur toute action sur une VM tierce. */
  pool: string;
  snippets_storage: string;
  /** URL d'OSIRIS telle que la voient les VM de cet hyperviseur. Vide = URL globale. */
  callback_url: string;
  /** Collecteur Zabbix des VM de cet hyperviseur. Vide = celui de leur organisation.
   *  Le collecteur dépend du SITE où la machine tourne, pas de son propriétaire :
   *  visé depuis l'hyperviseur, c'est presque toujours un voisin du même
   *  sous-réseau, et la supervision ne traverse aucun pare-feu. */
  zabbix_server: string;
  /** Clés publiques (une par ligne) posées chez root sur chaque VM Linux du site,
   *  en clé uniquement : le serveur PXE ou le bastion du site entre partout. */
  ssh_root_keys: string;
  /** Mot de passe SSH pour le compte d'administration du profil (jamais root),
   *  aléatoire et lisible sur la fiche de la machine. */
  ssh_password_login: boolean;
  organization_id: number | null;
  created_at: string;
}

export interface ProxmoxTemplate {
  vmid: number;
  /** Nœud qui détient la configuration du template. Le déploiement peut viser un
   *  autre nœud : sur un stockage partagé, OSIRIS clone vers celui qu'on choisit. */
  node?: string;
  name: string;
  status: string;
  cores: number;
  maxmem_gb: number;
  /** UUID SMBIOS : l'identité qui relie le modèle à son scellement. */
  uuid?: string;
  /** « windows » | « linux », d'après le type d'invité déclaré à l'hyperviseur ; « » = inconnu. */
  famille?: string;
  /** « ubuntu » | « debian » | « windows », d'après le type d'invité vSphere ou,
   *  à défaut, le nom du gabarit ; « » = inconnue. */
  distribution?: string;
  /** Ce qu'OSIRIS sait de ce modèle. `null` = il ne porte pas l'agent (ou n'a
   *  jamais été annoncé) ; un clone NU n'en rappellerait jamais. */
  osiris?: GabaritOsiris | null;
}

export interface GabaritOsiris {
  /** a_jour : scellé avec l'agent actuel · perime : avec un autre ·
   *  inconnu : marqué à la main, sans empreinte. */
  etat: 'a_jour' | 'perime' | 'inconnu';
  os: string;
  /** Construit avec le groupe LVM « osiris » : le clone naît sur UN disque, que
   *  le premier démarrage découpe (/, swap, volumes). Déclaré à la main. */
  lvm?: boolean;
  scelle_le: string | null;
}

export interface ProxmoxNode {
  node: string;
  status: string;
  cpu: number;
  maxcpu: number;
  mem_gb: number;
  maxmem_gb: number;
}

/** Réseau proposé au raccordement d'une VM — bridge Proxmox ou port group vSphere.
 *  `cidr` et `gateway` ne sont renseignés que si le NŒUD est lui-même sur ce VLAN,
 *  ce qui est l'exception : un réseau de VM n'est le plus souvent que commuté. */
/** Une VM telle que l'hyperviseur la voit (GET /hypervisors/{id}/inventory). */
export interface InventaireVm {
  vmid: number;
  nom: string;
  /** Nœud Proxmox, ou cluster vSphere. */
  noeud: string;
  etat: 'allumee' | 'eteinte';
  genre: 'vm' | 'conteneur';
  /** Une entrée par carte réseau. `source` : « agent » = lu dans la VM,
   *  « configuration » = déclaré (cloud-init, conteneur). */
  cartes: { reseau: string; ips: { ip: string; source: string }[] }[];
  /** Nom de la fiche OSIRIS de cette VM ; « » = posée à la main. */
  osiris: string;
}

export interface ProxmoxNetwork {
  iface: string;
  type: string;
  address: string;
  cidr: string;
  gateway: string;
  comments: string;
  /** Pourquoi ce réseau n'est pas proposé d'office à une VM ; vide s'il l'est.
   *  « hyperviseur » : il y a sa propre adresse (Ceph, sauvegarde, gestion) ;
   *  « pxe » : réseau d'amorçage, reconnu à son libellé. */
  reserve: '' | 'hyperviseur' | 'pxe';
}

/** Adressage connu d'un réseau, pour préremplir le formulaire de création.
 *
 *  `origines` dit d'où vient chaque valeur — « bridge » (lu en direct sur
 *  l'hyperviseur) ou « deploiement » (repris de ce qu'OSIRIS a déjà déployé là).
 *  L'afficher n'est pas cosmétique : une proposition sans provenance est une
 *  affirmation, et l'opérateur doit pouvoir la peser avant de la valider.
 *
 *  `occupees` liste les adresses qu'OSIRIS SAIT prises sur ce réseau — ses propres
 *  fiches, et rien d'autre. Aucune adresse n'est jamais proposée : OSIRIS ignore
 *  tout des machines posées à la main, et ne peut donc affirmer qu'une adresse est
 *  libre. */
export interface NetworkDefaults {
  bridge: string;
  libelle: string;
  reseau: string;
  prefixe: number;
  gateway: string;
  dns_servers: string;
  origines: Partial<Record<'reseau' | 'gateway' | 'dns_servers', string>>;
  occupees: string[];
}

/** Stockage d'un hyperviseur où OSIRIS peut écrire — pool Proxmox ou datastore
 *  vSphere, ramenés au même format. `node` vide = partagé par tout le cluster. */
export interface ClusterStorage {
  storage: string;
  node: string;
  type: string;
  shared: boolean;
  online: boolean;
  total_gb: number;
  avail_gb: number;
  used_pct: number;
  roles: string[];
}

export interface OsImage {
  id: number;
  name: string;
  version: string;
  os: string;
  status: string;   // queued/downloading/extracting/ready/failed
  progress: number;
  nfs_path: string;
  error: string | null;
  created_at: string;
}

export interface SnapshotEntry {
  name: string;
  description: string;
  snaptime: number;
  vmstate: boolean;
  parent?: string;
}

export interface AuditLogEntry {
  id: number;
  timestamp: string;
  user_email: string;
  action: string;
  target_mac: string | null;
  details: Record<string, unknown> | null;
}

// Événement du flux d'activité temps réel du dashboard (alimenté par le WebSocket dans App.tsx).
export interface LiveEvent {
  id: string;
  timestamp: number;
  mac: string;
  hostname: string;
  kind: 'status' | 'capture';
  status?: string;
  success?: boolean;
}

export const ACTION_META: Record<string, { label: string; cls: string }> = {
  login:            { label: 'Connexion',            cls: 'text-slate-400 border-slate-700' },
  create_machine:   { label: 'Machine créée',         cls: 'text-emerald-400 border-emerald-800' },
  update_machine:   { label: 'Machine modifiée',      cls: 'text-blue-400 border-blue-800' },
  delete_machine:   { label: 'Machine supprimée',     cls: 'text-red-400 border-red-800' },
  create_user:      { label: 'Utilisateur créé',      cls: 'text-emerald-400 border-emerald-800' },
  delete_user:      { label: 'Utilisateur supprimé',  cls: 'text-red-400 border-red-800' },
  create_org:       { label: 'Organisation créée',    cls: 'text-emerald-400 border-emerald-800' },
  delete_org:       { label: 'Organisation supprimée',cls: 'text-red-400 border-red-800' },
  create_image:     { label: 'Image téléchargée',     cls: 'text-blue-400 border-blue-800' },
  delete_image:     { label: 'Image supprimée',       cls: 'text-red-400 border-red-800' },
}

export const IMAGE_STATUS: Record<string, { label: string; bar: string; badge: string }> = {
  queued:      { label: 'En attente',     bar: 'bg-slate-500',   badge: 'text-slate-400 border-slate-700' },
  downloading: { label: 'Téléchargement', bar: 'bg-blue-500',    badge: 'text-blue-400 border-blue-800' },
  extracting:  { label: 'Extraction',     bar: 'bg-amber-500',   badge: 'text-amber-400 border-amber-800' },
  ready:       { label: 'Prête',          bar: 'bg-emerald-500', badge: 'text-emerald-400 border-emerald-800' },
  failed:      { label: 'Erreur',         bar: 'bg-red-500',     badge: 'text-red-400 border-red-800' },
}

export function formatDetails(d: Record<string, unknown> | null): string {
  if (!d) return '—'
  // Les champs vides ne disent rien : « client: · os: windows » (tour UX J1).
  const pleins = Object.entries(d).filter(([, v]) => v !== '' && v !== null && v !== undefined)
  // Que des champs vides : rien à dire, comme un objet vide ('' et non '—').
  return pleins.map(([k, v]) => `${k}: ${v}`).join(' · ')
}

export function formatMac(mac: string): string {
  return mac.match(/.{1,2}/g)?.join(':').toUpperCase() ?? mac
}

export const EMPTY_FORM: Machine = { mac: '', deploy_mac: '', client: '', os: 'windows', hostname: '', ou: '', organization_id: null, profile_id: null, driver_pack_id: null, hw_serial: '' }  // supervised : non choisi = selon qu'un collecteur Zabbix existe (cf. App)

export function authHeader(token: string) {
  return { 'Authorization': `Bearer ${token}` }
}
