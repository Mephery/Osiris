// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { etatLigne } from './etatLigne'
import MenuBouton, { MenuFlottant, type ActionMenu } from './MenuBouton'
import ConfirmationRedeploiement from './ConfirmationRedeploiement'
import { NOUVELLE, aDesModifications, ranger, reprendre, type Brouillons } from './brouillon'
import { copiable, copierFiche } from './copieFiche'
import { CatalogueApplications } from './CatalogueApplications'
import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Toaster, toast } from 'sonner'
import './App.css'
import type {
  AuthState, Organization, Machine, Profile, Application,
  DeploymentEvent, Hypervisor, OsImage, SnapshotEntry, LiveEvent, VpnTunnel,
  DomainConfig, DriverPack,
} from './types'
import { IMAGE_STATUS, EMPTY_FORM, authHeader } from './types'
import { lireReponse } from './api'
import {
  IcoOsiris, IcoSearch, IcoPencil, IcoCopy, IcoChevDown, IcoChevUp, IcoX, IcoGear,
  IcoSun, IcoMoon,
} from './icons'
import { applyTheme, preferredTheme, type Theme } from './theme'
import { LoginPage } from './LoginPage'
import { DashboardTab } from './DashboardTab'
import { JournalTab } from './JournalTab'
import { CaptureTab } from './CaptureTab'
import { DriversTab } from './DriversTab'
import { InfrastructureTab } from './InfrastructureTab'
import { SitesSection } from './SitesSection'
import { ReglagesServeur } from './ReglagesServeur'
import { EtatOsiris } from './EtatOsiris'
import { gravite, phraseResume, type Resume } from './etatOsiris'
import { ecrireAdresse, lireAdresse, type Onglet, type SousOngletAdmin } from './navigation'
import { SettingsModal } from './SettingsModal'
import { ProfilesSection } from './ProfilesSection'
import { OrganisationsSection } from './OrganisationsSection'
import { SkeletonRows } from './Skeleton'
import { MachineDetailPanel } from './MachineDetailPanel'
import { ResumeProfil } from './ResumeProfil'
import { SectionZabbix } from './SectionZabbix'
import { choixEffectif, choixPossible, decrireResultat, type ChoixZabbix, type EtatZabbix } from './zabbixRetrait'
import { CreationVm } from './CreationVm'
import { comparerDatesDeploiement, correspondDate, correspondProfil, correspondType, resteATraiter } from './filtresMachines'
import { profilParDefaut } from './vmForm'
import { fermerSiClicDehors } from './clicDehors'

const API_URL = import.meta.env.VITE_API_URL ?? ''
// ── Composant principal ────────────────────────────────────────────────────────

const AUTH_KEY = 'osiris_auth'

function loadAuth(): AuthState | null {
  try {
    const raw = localStorage.getItem(AUTH_KEY)
    return raw ? JSON.parse(raw) : null
  } catch { return null }
}

function saveAuth(a: AuthState | null) {
  if (a) localStorage.setItem(AUTH_KEY, JSON.stringify(a))
  else localStorage.removeItem(AUTH_KEY)
}

export default function App() {
  const [auth, setAuthState] = useState<AuthState | null>(loadAuth)
  const setAuth = (a: AuthState | null) => { saveAuth(a); setAuthState(a) }

  const [machines, setMachines]     = useState<Machine[]>([])
  // Toujours à jour, pour lire le hostname courant depuis le handler WebSocket (fermeture figée sur [auth]).
  const machinesRef = useRef<Machine[]>([])
  // Organisation filtrée, lue par le direct (qui ne se reconnecte pas à chaque changement).
  const orgRef = useRef<number | null>(null)
  useEffect(() => { machinesRef.current = machines }, [machines])
  const [orgs, setOrgs]             = useState<Organization[]>([])
  const [selectedOrg, setSelectedOrg] = useState<number | null>(null)
  useEffect(() => { orgRef.current = selectedOrg }, [selectedOrg])
  const [loading, setLoading]       = useState(true)
  const [error, setError]           = useState<string | null>(null)

  // Modale formulaire (création ET édition)
  const [isModalOpen, setIsModalOpen]   = useState(false)
  const [showVmCreate, setShowVmCreate] = useState(false)
  const [editingMac, setEditingMac]     = useState<string | null>(null)
  const [formData, setFormData]         = useState<Machine>(EMPTY_FORM)
  // Fiche telle qu'elle était à l'ouverture de la modale (cf. openEdit).
  const [formSnapshot, setFormSnapshot] = useState<Machine>(EMPTY_FORM)
  // Saisies gardées à la fermeture du formulaire (cf. brouillon.ts) : clé NOUVELLE
  // pour une création, la MAC pour une modification.
  const [brouillons, setBrouillons]     = useState<Brouillons>({})
  const [brouillonRepris, setBrouillonRepris] = useState(false)
  // Nom de la fiche recopiée dans le formulaire de création (null = création normale).
  const [copieDe, setCopieDe]           = useState<string | null>(null)
  // Filtres secondaires de la liste (OS, type, profil, date) dépliés.
  const [plusDeFiltres, setPlusDeFiltres] = useState(false)
  // Version installée, lue auprès de l'API : celle qui tourne, pas celle avec
  // laquelle l'interface a été compilée (décision « OSIRIS chez un client »).
  const [versionOsiris, setVersionOsiris] = useState<string | null>(null)
  useEffect(() => {
    fetch(`${API_URL}/health`)
      .then(r => (r.ok ? r.json() : null))
      .then((h: { version?: string } | null) => setVersionOsiris(h?.version && h.version !== 'inconnue' ? h.version : null))
      .catch(() => setVersionOsiris(null))
  }, [])
  // Voyant de l'état d'OSIRIS dans l'en-tête, vu de tous : un technicien sait
  // que la panne vient du serveur, pas de son PC (cf. EtatOsiris).
  const [resumeEtat, setResumeEtat] = useState<Resume | null>(null)
  const jetonAuth = auth?.token
  const lireResumeEtat = useCallback(() => {
    if (!jetonAuth) return
    fetch(`${API_URL}/etat/resume`, { headers: authHeader(jetonAuth) })
      .then(r => (r.ok ? r.json() : null))
      .then((e: { resume?: Resume } | null) => setResumeEtat(e?.resume ?? null))
      .catch(() => setResumeEtat(null))
  }, [jetonAuth])
  useEffect(() => {
    lireResumeEtat()
    const t = setInterval(lireResumeEtat, 5 * 60_000)
    return () => clearInterval(t)
  }, [lireResumeEtat])
  // Menu du clic droit sur une ligne de la liste.
  const [menuLigne, setMenuLigne] = useState<{ x: number; y: number; machine: Machine } | null>(null)
  const [submitError, setSubmitError]   = useState<string | null>(null)
  const [driverPacks, setDriverPacks]   = useState<DriverPack[]>([])

  // Confirmation suppression
  const [deletingMac, setDeletingMac]         = useState<string | null>(null)
  const [deleteDestroyVm, setDeleteDestroyVm] = useState(false)
  // Hôte Zabbix de la machine à supprimer : état lu à l'ouverture, choix de
  // l'opérateur (null = présélection, cf. choixEffectif)
  const [zabbixEtat, setZabbixEtat]           = useState<EtatZabbix | null>(null)
  const [zabbixChoisi, setZabbixChoisi]       = useState<ChoixZabbix | null>(null)
  const [vmPowerState, setVmPowerState]       = useState<Record<string, { status: string; cpu: number; mem_mb: number } | null>>({})
  const [vmPowerLoading, setVmPowerLoading]   = useState<Record<string, boolean>>({})
  const [snapshots, setSnapshots]             = useState<SnapshotEntry[]>([])
  const [snapshotsLoading, setSnapshotsLoading] = useState(false)
  const [snapshotCreating, setSnapshotCreating] = useState(false)
  const [newSnapName, setNewSnapName]         = useState('')
  const [newSnapDesc, setNewSnapDesc]         = useState('')

  // Redéploiement
  const [redeployingMac, setRedeployingMac] = useState<string | null>(null)
  // Machine dont on confirme le redéploiement (modale ConfirmationRedeploiement).
  const [redeployCible, setRedeployCible] = useState<Machine | null>(null)

  // Mot de passe one-time
  const [oneTimePassword, setOneTimePassword] = useState<{ hostname: string; password: string } | null>(null)

  // ── Navigation par onglets ─────────────────────────────────────────────────
  // L'onglet ouvert est dans l'adresse : une actualisation y ramène (cf. navigation.ts).
  const [activeTab, setActiveTab] = useState<Onglet>(() => lireAdresse(window.location.hash).onglet)

  // Sous-onglets de la section Administration (une seule section affichée à la fois → page moins longue + chargement paresseux)
  type AdminSubTab = SousOngletAdmin
  // Deux familles (tour UX A3) : ce qui prépare un déploiement, au quotidien,
  // et les clients et accès, réglés une fois. Elles avaient toutes le même
  // poids. Capture et Drivers, ponctuels, sont rangés à côté des images.
  // « OSIRIS » : le serveur lui-même (réglages propres au client, puis son état).
  const ADMIN_GROUPES: { titre: string; onglets: { id: AdminSubTab; label: string }[] }[] = [
    { titre: 'Déploiement', onglets: [
      { id: 'profiles', label: 'Profils' },
      { id: 'apps',     label: 'Applications' },
      { id: 'images',   label: 'Images OS' },
      { id: 'drivers',  label: 'Drivers' },
      { id: 'capture',  label: 'Capture' },
    ] },
    { titre: 'Clients et accès', onglets: [
      { id: 'orgs',     label: 'Organisations' },
      { id: 'users',    label: 'Utilisateurs' },
      { id: 'domains',  label: 'Domaines AD' },
      { id: 'vpn',      label: 'Tunnels VPN' },
    ] },
    { titre: 'OSIRIS', onglets: [
      { id: 'etat',     label: 'État' },
      { id: 'reglages', label: 'Réglages' },
    ] },
  ]
  const [adminSubTab, setAdminSubTab] = useState<AdminSubTab>(() => lireAdresse(window.location.hash).sousOnglet)
  // Un lien « #admin/… » ouvert par un technicien : ces onglets lui sont fermés,
  // il retombe sur Machines plutôt que sur une page vide.
  if (auth && auth.role !== 'admin' && activeTab !== 'machines' && activeTab !== 'dashboard') {
    setActiveTab('machines')
  }
  useEffect(() => {
    const voulue = ecrireAdresse(activeTab, adminSubTab)
    if (window.location.hash !== voulue) {
      window.history.replaceState(null, '', voulue || window.location.pathname + window.location.search)
    }
  }, [activeTab, adminSubTab])

  // ── Section admin : gestion des orgs et users ──────────────────────────────
  // Signal de rafraîchissement pour l'onglet Capture (incrémenté quand une capture se termine, cf. WebSocket)
  const [captureRefresh, setCaptureRefresh] = useState(0)
  // Flux d'activité temps réel du dashboard (alimenté par le WebSocket ci-dessous), les 30 derniers événements.
  const [liveEvents, setLiveEvents] = useState<LiveEvent[]>([])
  const [csvImporting, setCsvImporting] = useState(false)
  const [showCsvHint, setShowCsvHint]   = useState(false)
  const [csvHintDismiss, setCsvHintDismiss] = useState(false)
  const csvFileRef = useRef<HTMLInputElement>(null)
  const [users, setUsers]               = useState<{ id: number; email: string; role: string }[]>([])
  const [newUserEmail, setNewUserEmail] = useState('')
  const [newUserPass, setNewUserPass]   = useState('')
  const [newUserRole, setNewUserRole]   = useState('technician')
  // Thème clair / sombre. Déjà appliqué sur <html> au démarrage (cf. main.tsx) :
  // on ne fait que refléter l'état courant pour l'icône du bouton.
  const [theme, setTheme] = useState<Theme>(preferredTheme)
  // Application dont le script de post-installation Linux est déplié, s'il y en a une

  // ── Profils (liste partagée ; le state d'édition vit dans ProfilesSection) ──
  const [profiles, setProfiles] = useState<Profile[]>([])
  const [apps, setApps] = useState<Application[]>([])

  // ── Images OS ──────────────────────────────────────────────────────────────
  const [images, setImages] = useState<OsImage[]>([])
  const [newImage, setNewImage] = useState({ name: '', version: '', os: 'ubuntu', iso_url: '', wim_name: '' })

  // ── Infrastructure (Hyperviseurs) ──────────────────────────────────────────
  // hypervisors reste ici car l'onglet Machines l'utilise aussi (statut/console VM).
  const [hypervisors, setHypervisors]   = useState<Hypervisor[]>([])

  // ── Sélection en lot ──────────────────────────────────────────────────────
  const [selectedMacs, setSelectedMacs] = useState<Set<string>>(new Set())

  // ── Logs déploiement + historique ─────────────────────────────────────────
  const [deployLogs, setDeployLogs]         = useState<Record<string, string[]>>({})
  // Panneau latéral de détails machine : mac de la machine actuellement affichée, ou null si fermé.
  const [detailMac, setDetailMac]           = useState<string | null>(null)
  const [machineHistory, setMachineHistory] = useState<Record<string, DeploymentEvent[]>>({})
  const [bitlockerData, setBitlockerData] = useState<Record<string, { key: string | null, pin: string | null }>>({})
  const [lapsData, setLapsData] = useState<Record<string, { password: string; perime: boolean }>>({})

  const fetchHistory = (mac: string) => {
    if (!auth) return
    fetch(`${API_URL}/machines/${mac}/history`, { headers: authHeader(auth.token) })
      .then(r => r.ok ? r.json() : [])
      .then(data => setMachineHistory(prev => ({ ...prev, [mac]: data })))
      .catch(() => {})
  }

  // Recharge le journal depuis le serveur. Sans ça, l'affichage ne vit que du flux
  // WebSocket : un F5 ou une connexion en cours de déploiement montrait un panneau vide.
  const fetchDeployLogs = (mac: string) => {
    if (!auth) return
    fetch(`${API_URL}/machines/${mac}/logs`, { headers: authHeader(auth.token) })
      .then(r => r.ok ? r.json() : Promise.reject())
      .then(data => setDeployLogs(prev => ({ ...prev, [mac]: data.logs })))
      .catch(() => {})
  }

  // Le téléchargement passe par fetch et non par un simple lien : la route est
  // authentifiée, et un <a href> n'emporterait pas le jeton.
  const downloadDeployLogs = (mac: string) => {
    if (!auth) return
    fetch(`${API_URL}/machines/${mac}/logs.txt`, { headers: authHeader(auth.token) })
      .then(r => r.ok ? r.blob() : Promise.reject())
      .then(blob => {
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = `osiris-${machines.find(m => m.mac === mac)?.hostname ?? mac}.txt`
        a.click()
        URL.revokeObjectURL(url)
      })
      .catch(() => toast.error('Impossible de télécharger le journal'))
  }

  const fetchBitlockerKey = (mac: string) => {
    if (!auth) return
    fetch(`${API_URL}/machines/${mac}/bitlocker-key`, { headers: authHeader(auth.token) })
      .then(r => r.ok ? r.json() : Promise.reject())
      .then(data => setBitlockerData(prev => ({ ...prev, [mac]: { key: data.key, pin: data.pin } })))
      .catch(() => toast.error('Impossible de récupérer les données BitLocker'))
  }

  const fetchLapsPassword = (mac: string) => {
    if (!auth) return
    fetch(`${API_URL}/machines/${mac}/laps-password`, { headers: authHeader(auth.token) })
      .then(r => r.ok ? r.json() : Promise.reject())
      .then(data => setLapsData(prev => ({ ...prev, [mac]: { password: data.password, perime: !!data.perime } })))
      .catch(() => toast.error('Impossible de récupérer le mot de passe LAPS'))
  }

  // ── Acquittement d'un souci « À traiter » ──────────────────────────────────
  // On acquitte la raison AFFICHÉE : si elle change, la machine revient d'elle-même.
  const [aAcquitter, setAAcquitter] = useState<{ mac: string; hostname: string; raison: string } | null>(null)
  const [noteAcquittement, setNoteAcquittement] = useState('')

  const acquitter = () => {
    if (!auth || !aAcquitter) return
    const { mac, raison } = aAcquitter
    const note = noteAcquittement.trim()
    fetch(`${API_URL}/machines/${mac}/acquittement`, {
      method: 'POST',
      headers: { ...authHeader(auth.token), 'Content-Type': 'application/json' },
      body: JSON.stringify({ raison, note }),
    })
      .then(r => lireReponse(r, 'Acquittement refusé'))
      .then(() => {
        const acquittement = { raison, note, par: auth.email, le: new Date().toISOString() }
        setMachines(prev => prev.map(m => m.mac === mac ? { ...m, acquittement } : m))
        setAAcquitter(null); setNoteAcquittement('')
        toast.success('Souci acquitté : retiré de « À traiter »')
      })
      .catch((e: Error) => toast.error(e.message))
  }

  const annulerAcquittement = (mac: string) => {
    if (!auth) return
    fetch(`${API_URL}/machines/${mac}/acquittement`, { method: 'DELETE', headers: authHeader(auth.token) })
      .then(r => lireReponse(r, 'Annulation refusée'))
      .then(() => {
        setMachines(prev => prev.map(m => m.mac === mac ? { ...m, acquittement: null } : m))
        toast.success('De retour dans « À traiter »')
      })
      .catch((e: Error) => toast.error(e.message))
  }

  const saveNotes = (mac: string, notes: string) => {
    if (!auth) return
    fetch(`${API_URL}/machines/${mac}`, {
      method: 'PATCH',
      headers: { ...authHeader(auth.token), 'Content-Type': 'application/json' },
      body: JSON.stringify({ notes }),
    })
      .then(r => lireReponse(r, 'Sauvegarde des notes refusée'))
      .then(() => {
        setMachines(prev => prev.map(m => m.mac === mac ? { ...m, notes } : m))
        toast.success('Notes sauvegardees')
      })
      .catch((e: Error) => toast.error(e.message))
  }

  // ── Recherche + filtres ────────────────────────────────────────────────────
  const [search, setSearch]             = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [osFilter, setOsFilter]         = useState('')
  const [typeFilter, setTypeFilter]     = useState('')
  const [profilFilter, setProfilFilter] = useState('')
  const [dateFilter, setDateFilter]     = useState('')
  // « À traiter » remplace l'ancien filtre « Alertes smoke » : il l'englobe, et
  // celui-ci ne trouvait de toute façon rien (le champ n'était pas renvoyé).
  const [aTraiterFilter, setATraiterFilter] = useState(false)
  // Horloge des filtres « bloquée depuis… » et « déployée cette semaine » : lire
  // l'heure pendant le rendu le rendrait imprévisible. Mise à jour chaque minute.
  const [maintenant, setMaintenant] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setMaintenant(Date.now()), 60_000)
    return () => clearInterval(t)
  }, [])
  const [sortKey, setSortKey]           = useState<'hostname' | 'mac' | 'client' | 'os' | 'status' | 'date' | null>(null)
  const [sortDir, setSortDir]           = useState<'asc' | 'desc'>('asc')

  // Clic sur un en-tête de colonne : trie dessus, ou inverse le sens si déjà actif.
  // La date part du plus récent : on la trie presque toujours pour agir sur le
  // dernier déployé.
  const toggleSort = (key: 'hostname' | 'mac' | 'client' | 'os' | 'status' | 'date') => {
    if (sortKey === key) { setSortDir(d => d === 'asc' ? 'desc' : 'asc') }
    else { setSortKey(key); setSortDir(key === 'date' ? 'desc' : 'asc') }
  }

  const resetFilters = () => {
    setSearch(''); setStatusFilter(''); setOsFilter('')
    setTypeFilter(''); setProfilFilter(''); setDateFilter(''); setATraiterFilter(false)
  }
  const hasActiveFilter = !!(search || statusFilter || osFilter || typeFilter || profilFilter || dateFilter || aTraiterFilter)

  // ── Modale paramètres du compte (mot de passe, 2FA, clés API) ──────────────
  const [showSettingsModal, setShowSettingsModal] = useState(false)

  // Domaines AD par organisation
  const EMPTY_DOMAIN_CONFIG = { organization_id: 0, name: '', domain: '', join_user: '', join_password: '', default_ou: '', wifi_ssid: '', wifi_password: '', linux_sudo_group: '', linux_docker_group: '' }
  const [domainConfigs, setDomainConfigs] = useState<DomainConfig[]>([])
  const [newDomainConfig, setNewDomainConfig] = useState(EMPTY_DOMAIN_CONFIG)
  // id de la config AD en cours d'édition (null = mode création)
  const [editingDcId, setEditingDcId] = useState<number | null>(null)

  const startEditDomainConfig = (dc: DomainConfig) => {
    setEditingDcId(dc.id)
    // les mots de passe ne sont jamais renvoyés par l'API → champs laissés vides = « inchangé »
    setNewDomainConfig({
      organization_id: dc.organization_id, name: dc.name ?? '', domain: dc.domain ?? '',
      join_user: dc.join_user ?? '', join_password: '', default_ou: dc.default_ou ?? '',
      wifi_ssid: dc.wifi_ssid ?? '', wifi_password: '', linux_sudo_group: dc.linux_sudo_group ?? '', linux_docker_group: dc.linux_docker_group ?? '',
    })
  }

  const cancelEditDomainConfig = () => { setEditingDcId(null); setNewDomainConfig(EMPTY_DOMAIN_CONFIG) }

  const submitDomainConfig = () => {
    if (!auth) return
    if (!newDomainConfig.organization_id || !newDomainConfig.name || !newDomainConfig.domain) { toast.error('Organisation, nom et domaine requis'); return }
    if (editingDcId !== null) {
      // PATCH : on n'envoie les mots de passe que s'ils ont été saisis (vide = conserver l'existant, sinon on les effacerait)
      const body: Record<string, string> = {
        name: newDomainConfig.name, domain: newDomainConfig.domain, join_user: newDomainConfig.join_user,
        default_ou: newDomainConfig.default_ou, wifi_ssid: newDomainConfig.wifi_ssid,
        linux_sudo_group: newDomainConfig.linux_sudo_group, linux_docker_group: newDomainConfig.linux_docker_group,
      }
      if (newDomainConfig.join_password) body.join_password = newDomainConfig.join_password
      if (newDomainConfig.wifi_password) body.wifi_password = newDomainConfig.wifi_password
      fetch(`${API_URL}/domain-configs/${editingDcId}`, { method: 'PATCH', headers: { ...authHeader(auth.token), 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
        .then(r => lireReponse(r, 'Mise à jour refusée'))
        .then(() => { fetchDomainConfigs(auth.token); cancelEditDomainConfig(); toast.success('Configuration AD mise à jour') })
        .catch((e: Error) => toast.error(e.message))
    } else {
      fetch(`${API_URL}/domain-configs`, { method: 'POST', headers: { ...authHeader(auth.token), 'Content-Type': 'application/json' }, body: JSON.stringify(newDomainConfig) })
        .then(r => lireReponse(r, 'Création refusée'))
        .then(() => { fetchDomainConfigs(auth.token); setNewDomainConfig(EMPTY_DOMAIN_CONFIG); toast.success('Configuration AD ajoutée') })
        .catch((e: Error) => toast.error(e.message))
    }
  }

  // Tunnels VPN clients (routage site-à-site)
  const [vpnTunnels, setVpnTunnels] = useState<VpnTunnel[]>([])
  const [newVpnTunnel, setNewVpnTunnel] = useState({ organization_id: 0, name: '', ovpn_config: '', remote_dns: '', route_cidr: '', vpn_username: '', vpn_password: '', requires_totp: false, enabled: true })
  const [applyingTunnelId, setApplyingTunnelId] = useState<number | null>(null)
  const [dureeTunnel, setDureeTunnel] = useState<Record<number, number>>({})

  // Login 2FA
  const [pendingTotp, setPendingTotp] = useState<{temp_token: string} | null>(null)
  const [totpLoginCode, setTotpLoginCode] = useState('')

  // ── Chargement des données ──────────────────────────────────────────────────

  // `loading` ne vaut vrai qu'au PREMIER chargement (valeur initiale). Le remettre
  // à vrai à chaque rafraîchissement remplaçait le tableau par des lignes
  // fantômes après chaque action : la page clignotait. Le tableau reste désormais
  // en place pendant sa mise à jour.
  const fetchAll = useCallback((token: string, orgFilter: number | null = null) => {
    const url = orgFilter ? `${API_URL}/machines?org_id=${orgFilter}` : `${API_URL}/machines`
    fetch(url, { headers: authHeader(token) })
      .then((res) => { if (res.status === 401) { setAuth(null); throw new Error("Session expirée") } if (!res.ok) throw new Error("Erreur API"); return res.json() })
      // L'erreur s'efface au SUCCÈS : sinon une erreur précédente (ex. « Session
      // expirée ») restait affichée après une reconnexion réussie
      // L'avancement DISM n'arrive QUE par le direct : une relecture ne doit pas
      // le remettre à zéro en plein déploiement.
      .then((data: Machine[]) => {
        setMachines(prev => {
          const avancement = new Map(prev.map(m => [m.mac, m.dism_progress]))
          return data.map(m => m.dism_progress === undefined && avancement.get(m.mac) !== undefined
            ? { ...m, dism_progress: avancement.get(m.mac) } : m)
        })
        setError(null); setLoading(false)
      })
      .catch((err) => { setError(err.message); setLoading(false) })
  }, [])

  const fetchOrgs = useCallback((token: string) => {
    fetch(`${API_URL}/organizations`, { headers: authHeader(token) })
      .then((res) => { if (res.status === 401) setAuth(null); return res.ok ? res.json() : [] })
      .then((data) => setOrgs(Array.isArray(data) ? data : []))
      .catch(() => {})
  }, [])

  const fetchUsers = useCallback((token: string) => {
    fetch(`${API_URL}/users`, { headers: authHeader(token) })
      .then((res) => { if (res.status === 401) setAuth(null); return res.ok ? res.json() : [] })
      .then((data) => setUsers(Array.isArray(data) ? data : []))
      .catch(() => {})
  }, [])

  const fetchImages = useCallback((token: string) => {
    fetch(`${API_URL}/images`, { headers: authHeader(token) })
      .then((res) => { if (res.status === 401) setAuth(null); return res.ok ? res.json() : [] })
      .then((data) => setImages(Array.isArray(data) ? data : []))
      .catch(() => {})
  }, [])

  const fetchProfiles = useCallback((token: string) => {
    fetch(`${API_URL}/profiles`, { headers: authHeader(token) })
      .then((res) => { if (res.status === 401) setAuth(null); return res.ok ? res.json() : [] })
      .then((data) => setProfiles(Array.isArray(data) ? data : []))
      .catch(() => {})
  }, [])

  const fetchDriverPacks = useCallback((token: string) => {
    fetch(`${API_URL}/drivers`, { headers: authHeader(token) })
      .then((res) => res.ok ? res.json() : [])
      .then((data) => setDriverPacks(Array.isArray(data) ? data.filter((p: DriverPack) => p.status === 'ready') : []))
      .catch(() => {})
  }, [])

  const fetchApps = useCallback((token: string) => {
    fetch(`${API_URL}/apps`, { headers: authHeader(token) })
      .then((res) => res.ok ? res.json() : [])
      .then((data) => setApps(Array.isArray(data) ? data : []))
      .catch(() => {})
  }, [])


  const fetchDomainConfigs = useCallback((token: string, orgId?: number) => {
    const url = orgId ? `${API_URL}/domain-configs?org_id=${orgId}` : `${API_URL}/domain-configs`
    fetch(url, { headers: authHeader(token) })
      .then(r => r.ok ? r.json() : [])
      .then(setDomainConfigs)
      .catch(() => {})
  }, [])

  const fetchVpnTunnels = useCallback((token: string, orgId?: number) => {
    const url = orgId ? `${API_URL}/vpn-tunnels?org_id=${orgId}` : `${API_URL}/vpn-tunnels`
    fetch(url, { headers: authHeader(token) })
      .then(r => r.ok ? r.json() : [])
      .then(setVpnTunnels)
      .catch(() => {})
  }, [setVpnTunnels])

  const fetchHypervisors = useCallback((token: string) => {
    fetch(`${API_URL}/hypervisors`, { headers: authHeader(token) })
      .then(r => { if (r.status === 401) setAuth(null); return r.ok ? r.json() : [] })
      .then((data) => setHypervisors(Array.isArray(data) ? data : []))
      .catch(() => {})
  }, [])

  const submitTotpLogin = () => {
    if (!pendingTotp) return
    fetch(`${API_URL}/auth/totp/verify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ temp_token: pendingTotp.temp_token, code: totpLoginCode }),
    })
      .then(r => r.ok ? r.json() : Promise.reject())
      .then(data => {
        const token = data.access_token
        const payload = JSON.parse(atob(token.split('.')[1]))
        setAuth({ token, role: payload.role, email: payload.email })
        setPendingTotp(null)
        setTotpLoginCode('')
      })
      .catch(() => toast.error('Code incorrect'))
  }

  // L'export était un simple lien : le navigateur ne joint pas le jeton à un lien,
  // l'API répondait 401 à chaque clic. On télécharge donc en passant le jeton,
  // puis on remet le fichier au navigateur.
  const exporterCsv = () => {
    if (!auth) return
    fetch(`${API_URL}/machines/export`, { headers: authHeader(auth.token) })
      .then(r => { if (!r.ok) throw new Error("L'export a échoué"); return r.blob() })
      .then(blob => {
        const url = URL.createObjectURL(blob)
        const lien = document.createElement('a')
        lien.href = url
        lien.download = 'osiris-machines.csv'
        lien.click()
        URL.revokeObjectURL(url)
      })
      .catch(err => toast.error(err.message))
  }

  const handleCsvImport = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file || !auth) return
    setCsvImporting(true)
    file.text().then(text =>
      fetch(`${API_URL}/machines/import`, {
        method: 'POST',
        headers: { 'Content-Type': 'text/csv', ...authHeader(auth.token) },
        body: text,
      })
        .then(r => lireReponse<{ created: number; skipped: number; errors?: string[] }>(r, 'Import refusé'))
        .then(res => {
          fetchAll(auth.token, selectedOrg)
          const msg = `${res.created} machine(s) importée(s)${res.skipped ? `, ${res.skipped} ignorée(s)` : ''}${res.errors?.length ? `, ${res.errors.length} erreur(s)` : ''}`
          if (res.errors?.length) toast.error(msg); else toast.success(msg)
        })
        .catch((e: Error) => toast.error(e.message))
        .finally(() => { setCsvImporting(false); e.target.value = '' })
    )
  }




  useEffect(() => {
    if (!auth) return
    fetchAll(auth.token, selectedOrg)
    fetchOrgs(auth.token)
    fetchProfiles(auth.token)
    if (auth.role === 'admin') { fetchUsers(auth.token); fetchImages(auth.token); fetchApps(auth.token); fetchDriverPacks(auth.token); fetchHypervisors(auth.token) }
  }, [auth, selectedOrg, fetchAll, fetchOrgs, fetchProfiles, fetchUsers, fetchImages, fetchApps, fetchDriverPacks, fetchHypervisors])

  useEffect(() => {
    if (!auth) return
    if (auth.role !== 'admin') return
    // Chargement paresseux : on ne récupère les données d'une section que quand son sous-onglet est ouvert
    if (activeTab === 'admin') {
      // Les profils listent aussi les fiches AD : c'est là qu'on en choisit une.
      if (adminSubTab === 'domains' || adminSubTab === 'profiles') fetchDomainConfigs(auth.token)
      else if (adminSubTab === 'vpn') fetchVpnTunnels(auth.token)
    }
    else if (activeTab === 'infrastructure') fetchHypervisors(auth.token)
  }, [activeTab, adminSubTab, auth, fetchDomainConfigs, fetchVpnTunnels, fetchHypervisors])

  // Auto-refresh des images en cours de téléchargement/extraction
  useEffect(() => {
    if (!auth) return
    const inProgress = images.some(i => ['queued', 'downloading', 'extracting'].includes(i.status))
    if (!inProgress) return
    const interval = setInterval(() => fetchImages(auth.token), 2000)
    return () => clearInterval(interval)
  }, [auth, images, fetchImages])

  // ── WebSocket : mises à jour de statut en temps réel ───────────────────────
  useEffect(() => {
    if (!auth) return
    let ws: WebSocket
    let reconnectTimer: ReturnType<typeof setTimeout>
    let relectureTimer: ReturnType<typeof setTimeout> | undefined

    const connect = () => {
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      const wsUrl = `${proto}//${window.location.host}/ws/machines`
      ws = new WebSocket(wsUrl)
      // Le jeton en premier message : le serveur ne diffuse rien avant de l'avoir
      // vérifié (un WebSocket ne porte pas d'en-tête, et l'URL finit dans les journaux).
      ws.onopen = () => ws.send(auth.token)

      ws.onmessage = (event) => {
        const msg = JSON.parse(event.data)
        const { mac } = msg
        // Le direct ne porte que statut, avancement et tests ; tout le reste de la
        // fiche (clés, inventaire, IP, contrôles en échec…) ne se voyait qu'après
        // avoir rafraîchi la page. On relit donc la liste — regroupé : un
        // déploiement envoie plusieurs messages à la suite.
        if (msg.type === 'fiche' || msg.type === 'smoke' || msg.status !== undefined) {
          // Une nouvelle clé (ou un redéploiement) rend périmée celle qu'on avait
          // affichée : on l'oublie, le bouton « Afficher » relira la bonne.
          if (msg.type === 'fiche' || msg.status === 'pending') {
            const oublier = <T,>(prev: Record<string, T>) => {
              if (!(mac in prev)) return prev
              const n = { ...prev }; delete n[mac]; return n
            }
            setBitlockerData(oublier); setLapsData(oublier)
          }
          clearTimeout(relectureTimer)
          relectureTimer = setTimeout(() => fetchAll(auth.token, orgRef.current), 1500)
        }
        if (msg.type === 'fiche') return
        if (msg.log_line !== undefined) {
          setDeployLogs((prev) => ({
            ...prev,
            [mac]: [...(prev[mac] ?? []), msg.log_line],
          }))
        } else if (msg.dism_progress !== undefined) {
          setMachines((prev) =>
            prev.map((m: Machine) => m.mac === mac ? { ...m, dism_progress: msg.dism_progress } : m)
          )
        } else if (msg.type === 'capture_done') {
          if (msg.success) {
            toast.success(`Capture terminée — ${msg.mac}`)
          } else {
            toast.error(`Échec de la capture — ${msg.mac}`)
          }
          setCaptureRefresh(n => n + 1)
          const hostname = machinesRef.current.find(m => m.mac === mac)?.hostname ?? mac
          setLiveEvents(prev => [{ id: `${Date.now()}-${mac}`, timestamp: Date.now(), mac, hostname, kind: 'capture' as const, success: msg.success }, ...prev].slice(0, 30))
        } else if (msg.type === 'smoke') {
          // Résultats des tests post-déploiement : ils ne touchent PAS au statut
          setMachines((prev) =>
            prev.map((m: Machine) => m.mac === mac ? { ...m, smoke_status: msg.smoke_status, smoke_results: JSON.stringify(msg.tests) } : m)
          )
        } else {
          const { status, deployed_at } = msg
          if (status === 'pending') setDeployLogs((prev) => { const n = { ...prev }; delete n[mac]; return n })
          setMachines((prev) =>
            prev.map((m: Machine) => m.mac === mac ? { ...m, status, deployed_at: deployed_at ?? m.deployed_at, dism_progress: status === 'deployed' ? 100 : m.dism_progress } : m)
          )
          const hostname = machinesRef.current.find(m => m.mac === mac)?.hostname ?? mac
          setLiveEvents(prev => [{ id: `${Date.now()}-${mac}`, timestamp: Date.now(), mac, hostname, kind: 'status' as const, status }, ...prev].slice(0, 30))
        }
      }

      ws.onclose = () => {
        reconnectTimer = setTimeout(connect, 3000)
      }

      ws.onerror = () => {}
    }

    connect()
    return () => { clearTimeout(reconnectTimer); clearTimeout(relectureTimer); ws?.close() }
  }, [auth, fetchAll])

  if (pendingTotp) return (
    <div className="min-h-screen flex items-center justify-center p-4">
      <div className="w-full max-w-sm space-y-4">
        <h1 className="text-white text-lg font-bold text-center">Double authentification</h1>
        <p className="text-slate-400 text-xs text-center">Saisissez le code a 6 chiffres de votre application d'authentification</p>
        <input autoFocus maxLength={6} placeholder="000000" value={totpLoginCode}
          onChange={e => setTotpLoginCode(e.target.value.replace(/\D/g, ''))}
          onKeyDown={e => e.key === 'Enter' && submitTotpLogin()}
          className="osiris-input text-center text-xl tracking-widest font-mono w-full" />
        <button onClick={submitTotpLogin} className="osiris-btn w-full">Vérifier</button>
        <button onClick={() => { setPendingTotp(null); setTotpLoginCode('') }} className="osiris-btn-ghost w-full text-xs">Retour</button>
      </div>
    </div>
  )
  if (!auth) return <LoginPage onLogin={setAuth} onTotpRequired={token => setPendingTotp({ temp_token: token })} />

  // ── Modale helpers ──────────────────────────────────────────────────────────

  const openEdit = (machine: Machine) => {
    setEditingMac(machine.mac)
    setFormData(reprendre(machine, brouillons[machine.mac]))
    setBrouillonRepris(!!brouillons[machine.mac])
    // Photo de la fiche telle qu'ouverte. À l'enregistrement on ne renvoie que
    // les champs qui en diffèrent : sans ça, un PATCH réécrivait TOUS les champs
    // avec les valeurs chargées à l'ouverture, écrasant en silence ce qui avait
    // changé entre-temps (le 2026-07-16, un driver_pack_id corrigé côté serveur
    // est ainsi revenu à l'ancienne valeur).
    setFormSnapshot({ ...machine })
    setSubmitError(null)
    setIsModalOpen(true)
  }

  const openCreate = () => {
    setEditingMac(null)
    // La base d'une création sert aussi de photo : le brouillon en est l'écart.
    const base = { ...EMPTY_FORM, organization_id: selectedOrg }
    setFormSnapshot(base)
    setFormData(reprendre(base, brouillons[NOUVELLE]))
    setBrouillonRepris(!!brouillons[NOUVELLE])
    setCopieDe(null)
    setSubmitError(null)
    setIsModalOpen(true)
  }

  // Copie de fiche (déploiement de modèles à la chaîne) : une création préremplie.
  // La base reste le formulaire VIDE : le brouillon garde donc aussi ce qui a été
  // recopié, et « Vider » repart de zéro.
  const openCopie = (source: Machine) => {
    setEditingMac(null)
    setFormSnapshot({ ...EMPTY_FORM, organization_id: selectedOrg })
    setFormData(copierFiche(source, machines.map(m => m.hostname)))
    setBrouillonRepris(false)
    setCopieDe(source.hostname)
    setSubmitError(null)
    setIsModalOpen(true)
  }

  // Fermer, par n'importe quel chemin, GARDE la saisie : seul le bouton « Vider »
  // l'efface, et un enregistrement réussi l'oublie.
  const closeModal = () => {
    setBrouillons(prev => ranger(prev, editingMac ?? NOUVELLE, formData, formSnapshot))
    setIsModalOpen(false); setEditingMac(null)
  }
  // Actions d'une ligne de la liste : menu « ⋯ » et clic droit (mêmes entrées).
  const actionsLigne = (machine: Machine): ActionMenu[] => [
    { libelle: 'Ouvrir la fiche', onClick: () => openDetail(machine.mac) },
    { libelle: 'Modifier la fiche…', onClick: () => openEdit(machine) },
    ...(copiable(machine) ? [{ libelle: 'Copier la fiche (nouveau PC)…', onClick: () => openCopie(machine) }] : []),
    ...(machine.acquittement && etatLigne(machine, maintenant).acquitte
      ? [{ libelle: 'Remettre dans « À traiter »', onClick: () => annulerAcquittement(machine.mac) }] : []),
    ...((machine.status === 'deployed' || machine.status === 'failed')
      ? [{ libelle: 'Redéployer…', danger: true, desactive: redeployingMac === machine.mac, onClick: () => handleRedeploy(machine) }] : []),
    ...(auth.role === 'admin' ? [{ libelle: 'Supprimer…', danger: true, onClick: () => ouvrirSuppression(machine.mac) }] : []),
  ]

  const fermerApresEnregistrement = () => {
    setBrouillons(prev => ranger(prev, editingMac ?? NOUVELLE, formSnapshot, formSnapshot))
    setIsModalOpen(false); setEditingMac(null)
  }
  const viderFormulaire = () => {
    setFormData({ ...formSnapshot })
    setBrouillons(prev => ranger(prev, editingMac ?? NOUVELLE, formSnapshot, formSnapshot))
    setBrouillonRepris(false)
    setCopieDe(null)
  }

  // ── Soumission formulaire machine ───────────────────────────────────────────

  const handleSubmit = (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    setSubmitError(null)
    const isEdit = editingMac !== null
    const url    = isEdit ? `${API_URL}/machines/${editingMac}` : `${API_URL}/machines`
    const method = isEdit ? 'PATCH' : 'POST'

    // En édition, on n'envoie QUE les champs réellement modifiés. Renvoyer le
    // formulaire entier réécrivait des champs auxquels on n'avait pas touché,
    // avec les valeurs lues à l'ouverture de la modale — donc périmées dès que
    // le serveur ou quelqu'un d'autre les avait changées entre-temps.
    const payload = isEdit
      ? Object.fromEntries(
          (Object.keys(formData) as (keyof Machine)[])
            .filter((k) => formData[k] !== formSnapshot[k])
            .map((k) => [k, formData[k]]),
        )
      : formData

    if (isEdit && Object.keys(payload).length === 0) {
      closeModal()
      return
    }

    fetch(url, {
      method,
      headers: { 'Content-Type': 'application/json', ...authHeader(auth.token) },
      body: JSON.stringify(payload),
    })
      .then(async (res) => {
        if (!res.ok) { const err = await res.json(); throw new Error(err.detail || "Erreur") }
        return isEdit ? null : res.json()
      })
      .then((data) => {
        fermerApresEnregistrement()
        if (data?.password) setOneTimePassword({ hostname: data.hostname, password: data.password })
        else { fetchAll(auth.token, selectedOrg); if (isEdit) toast.success('Machine mise à jour') }
      })
      .catch((err) => setSubmitError(err.message))
  }

  // ── Suppression machine ─────────────────────────────────────────────────────

  // L'état Zabbix est lu à l'ouverture de la fenêtre : la section ne s'affiche
  // que s'il y a vraiment un hôte à traiter.
  const ouvrirSuppression = (mac: string) => {
    setDeletingMac(mac)
    setDeleteDestroyVm(false)
    setZabbixEtat(null)
    setZabbixChoisi(null)
    fetch(`${API_URL}/machines/${mac}/zabbix`, { headers: authHeader(auth.token) })
      .then(r => (r.ok ? r.json() : null))
      .then(setZabbixEtat)
      .catch(() => setZabbixEtat(null))
  }

  const fermerSuppression = () => { setDeletingMac(null); setDeleteDestroyVm(false) }

  const handleDelete = (mac: string) => {
    const params = new URLSearchParams()
    if (deleteDestroyVm) params.set('destroy_proxmox', 'true')
    if (choixPossible(zabbixEtat)) params.set('zabbix', choixEffectif(zabbixChoisi, deleteDestroyVm))
    const hostname = machines.find(m => m.mac === mac)?.hostname ?? mac
    // Le serveur dit pourquoi (VM qui n'a pas pu être détruite, numéro attribué
    // à une autre VM…) : « Erreur suppression » ne laissait rien à faire.
    fetch(`${API_URL}/machines/${mac}${params.size ? `?${params}` : ''}`,
          { method: 'DELETE', headers: authHeader(auth.token) })
      .then(r => lireReponse<{ zabbix?: string } | null>(r, 'Erreur suppression'))
      .then((corps) => {
        fermerSuppression()
        fetchAll(auth.token, selectedOrg)
        const msg = decrireResultat(corps?.zabbix, hostname)
        if (msg && corps?.zabbix?.startsWith('echec')) toast.warning(msg, { duration: 15000 })
        else if (msg) toast.success(msg)
      })
      .catch((err) => toast.error(err.message, { duration: 10000 }))
  }

  const handleVmPower = (mac: string, action: string) => {
    setVmPowerLoading(prev => ({ ...prev, [mac]: true }))
    fetch(`${API_URL}/machines/${mac}/vm-power`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeader(auth.token) },
      body: JSON.stringify({ action }),
    }).then(r => lireReponse(r, 'Commande VM refusée'))
      .then(() => toast.success(`VM : ${action} envoyé`))
      .catch((e: Error) => toast.error(e.message))
      .finally(() => {
        setVmPowerLoading(prev => ({ ...prev, [mac]: false }))
        // Refresh statut après 3s
        setTimeout(() => fetchVmStatus(mac), 3000)
      })
  }

  const fetchVmStatus = (mac: string) => {
    fetch(`${API_URL}/machines/${mac}/vm-status`, { headers: authHeader(auth.token) })
      .then(r => r.ok ? r.json() : null)
      .then(data => { if (data) setVmPowerState(prev => ({ ...prev, [mac]: data })) })
      .catch(() => {})
  }

  const fetchSnapshots = (mac: string) => {
    setSnapshotsLoading(true)
    fetch(`${API_URL}/machines/${mac}/snapshots`, { headers: authHeader(auth.token) })
      .then(r => r.ok ? r.json() : Promise.reject())
      .then((data: SnapshotEntry[]) => setSnapshots(data))
      .catch(() => toast.error('Impossible de charger les snapshots'))
      .finally(() => setSnapshotsLoading(false))
  }

  // Ouvre le panneau latéral de détails pour une machine (logs, historique, BitLocker/LAPS, VM+snapshots).
  const openDetail = (mac: string) => {
    setDetailMac(mac)
    fetchHistory(mac)
    fetchDeployLogs(mac)
    const m = machines.find(x => x.mac === mac)
    if (m?.proxmox_vm_id) {
      fetchVmStatus(mac)
      fetchSnapshots(mac)
    }
  }

  const handleCreateSnapshot = (mac: string) => {
    if (!newSnapName.trim()) return
    setSnapshotCreating(true)
    fetch(`${API_URL}/machines/${mac}/snapshots`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeader(auth.token) },
      body: JSON.stringify({ name: newSnapName.trim(), description: newSnapDesc.trim() }),
    }).then(r => lireReponse(r, 'Création du snapshot refusée'))
      .then(() => { toast.success('Snapshot créé'); setNewSnapName(''); setNewSnapDesc(''); fetchSnapshots(mac) })
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setSnapshotCreating(false))
  }

  const handleRollback = (mac: string, name: string) => {
    toast(`Restaurer le snapshot "${name}" ?`, {
      description: 'La VM sera arrêtée puis restaurée à cet état.',
      action: {
        label: 'Restaurer',
        onClick: () => {
          fetch(`${API_URL}/machines/${mac}/snapshots/${encodeURIComponent(name)}/rollback`, {
            method: 'POST', headers: authHeader(auth.token),
          }).then(r => lireReponse(r, 'Rollback refusé'))
            .then(() => { toast.success('Rollback en cours…'); setTimeout(() => fetchVmStatus(mac), 5000) })
            .catch((e: Error) => toast.error(e.message))
        },
      },
    })
  }

  const handleDeleteSnapshot = (mac: string, name: string) => {
    fetch(`${API_URL}/machines/${mac}/snapshots/${encodeURIComponent(name)}`, {
      method: 'DELETE', headers: authHeader(auth.token),
    }).then(r => lireReponse(r, 'Suppression du snapshot refusée'))
      .then(() => { toast.success('Snapshot supprimé'); fetchSnapshots(mac) })
      .catch((e: Error) => toast.error(e.message))
  }

  // ── Redéploiement machine ───────────────────────────────────────────────────

  // Un seul bouton « Redéployer ». Il y en avait deux, presque identiques, dont
  // l'un réinstallait SANS confirmation et l'autre oubliait de renvoyer une VM
  // Windows sur son CD d'installation. `redeploy-now` fait les deux choses justes.
  // Confirmation par modale (04/12) : le toast ne rappelait que le nom, et une
  // machine en service a été réinstallée à la place d'une autre au nom voisin.
  const handleRedeploy = (machine: Machine) => setRedeployCible(machine)
  const confirmerRedeploiement = () => {
    if (!redeployCible) return
    const { mac, hostname } = redeployCible
    setRedeployCible(null)
    setRedeployingMac(mac)
    fetch(`${API_URL}/machines/${mac}/redeploy-now`, { method: 'POST', headers: authHeader(auth.token) })
      .then((res) => lireReponse(res, 'Le redéploiement a été refusé'))
      .then(() => { fetchAll(auth.token); toast.success(`${hostname} — en attente de déploiement`) })
      .catch((err) => toast.error(err.message))
      .finally(() => setRedeployingMac(null))
  }

  const handleDeleteUser = (id: number) => {
    fetch(`${API_URL}/users/${id}`, { method: 'DELETE', headers: authHeader(auth.token) })
      .then(r => lireReponse(r, 'Suppression refusée'))
      .then(() => { fetchUsers(auth.token); toast.success('Utilisateur supprimé') })
      .catch((e: Error) => toast.error(e.message))
  }

  // ── Admin : créer utilisateur ───────────────────────────────────────────────

  const handleCreateUser = (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    fetch(`${API_URL}/users`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeader(auth.token) },
      body: JSON.stringify({ email: newUserEmail, password: newUserPass, role: newUserRole }),
    })
      // Le `detail` de l'API, pas un « Erreur création » muet : c'est lui qui dit
      // POURQUOI un mot de passe est refusé. Sans lui, on retente en boucle des
      // variantes qui échouent toutes pour la même raison invisible — exactement
      // le genre de mur que la politique de mot de passe est censée éviter.
      .then((res) => lireReponse(res, 'Création refusée'))
      .then(() => { setNewUserEmail(''); setNewUserPass(''); fetchUsers(auth.token); toast.success('Utilisateur créé') })
      .catch((err) => toast.error(err.message))
  }

  // ── Admin : catalogue d'applications ────────────────────────────────────────

  const handlePatchApp = (id: number, patch: Partial<Application>) => {
    fetch(`${API_URL}/apps/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json', ...authHeader(auth.token) },
      body: JSON.stringify(patch),
    })
      .then((res) => lireReponse(res, 'Enregistrement refusé'))
      .then(() => { fetchApps(auth.token); toast.success('Application mise à jour') })
      .catch((err) => toast.error(err.message))
  }

  const handleDeleteApp = (id: number) => {
    fetch(`${API_URL}/apps/${id}`, { method: 'DELETE', headers: authHeader(auth.token) })
      .then(r => lireReponse(r, 'Suppression refusée'))
      .then(() => { fetchApps(auth.token); toast.success('Application supprimée') })
      .catch((e: Error) => toast.error(e.message))
  }

  const handleCreateImage = (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    fetch(`${API_URL}/images`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeader(auth!.token) },
      body: JSON.stringify(newImage),
    })
      .then((res) => lireReponse(res, 'Création refusée'))
      .then(() => { setNewImage({ name: '', version: '', os: 'ubuntu', iso_url: '', wim_name: '' }); fetchImages(auth!.token); toast.success('Image ajoutée — téléchargement en cours') })
      .catch((err) => toast.error(err.message))
  }

  const handleDeleteImage = (id: number) => {
    fetch(`${API_URL}/images/${id}`, { method: 'DELETE', headers: authHeader(auth!.token) })
      .then(r => lireReponse(r, 'Suppression refusée'))
      .then(() => { fetchImages(auth!.token); toast.success('Image supprimée') })
      .catch((e: Error) => toast.error(e.message))
  }

  // ── Sélection en lot ──────────────────────────────────────────────────────
  const toggleSelect = (mac: string) =>
    setSelectedMacs(prev => { const s = new Set(prev); if (s.has(mac)) s.delete(mac); else s.add(mac); return s })

  const toggleSelectAll = () =>
    setSelectedMacs(selectedMacs.size === filteredMachines.length && filteredMachines.length > 0
      ? new Set()
      : new Set(filteredMachines.map(m => m.mac)))

  // Réinstaller plusieurs machines partait en UN clic, sans confirmation — et sans
  // rien dire ensuite, ni succès ni échec.
  const handleBatchRedeploy = () => {
    const n = selectedMacs.size
    if (n === 0) return
    toast(`Redéployer ${n} machine${n > 1 ? 's' : ''} ?`, {
      description: `${n > 1 ? 'Elles seront toutes RÉINSTALLÉES' : 'Elle sera RÉINSTALLÉE'} : disque effacé au prochain démarrage.`,
      action: {
        label: 'Réinstaller',
        onClick: () => {
          fetch(`${API_URL}/machines/batch-status`, {
            method: 'POST',
            headers: { ...authHeader(auth!.token), 'Content-Type': 'application/json' },
            body: JSON.stringify({ macs: Array.from(selectedMacs), status: 'pending' }),
          }).then(async r => {
            const { updated } = await lireReponse<{ updated: string[] }>(r, 'Le redéploiement en lot a été refusé')
            toast.success(`${updated.length} machine${updated.length > 1 ? 's' : ''} en attente de déploiement`)
            setSelectedMacs(new Set())
            fetchAll(auth!.token)
          }).catch(err => toast.error(err.message))
        },
      },
      cancel: { label: 'Annuler', onClick: () => {} },
      duration: 10000,
    })
  }

  const orgName     = (id: number | null | undefined) => orgs.find(o => o.id === id)?.name ?? '—'
  const profileName = (id: number | null | undefined) => profiles.find(p => p.id === id)?.name ?? null

  const filteredMachines = machines.filter(m => {
    const q = search.toLowerCase()
    const matchSearch = !q || m.hostname.toLowerCase().includes(q) || m.client.toLowerCase().includes(q) || m.mac.includes(q) || (m.user_name ?? '').toLowerCase().includes(q)
    const matchStatus = !statusFilter || m.status === statusFilter
    const matchOs     = !osFilter     || m.os === osFilter
    return matchSearch && matchStatus && matchOs
      && correspondType(m, typeFilter) && correspondProfil(m, profilFilter)
      && correspondDate(m, dateFilter, maintenant)
      && (!aTraiterFilter || resteATraiter(m, maintenant) !== null)
  })

  // Tri d'affichage (ne touche ni aux compteurs ni à la sélection, qui restent sur filteredMachines).
  const sortedMachines = sortKey === 'date'
    ? [...filteredMachines].sort((a, b) => comparerDatesDeploiement(a, b, sortDir))
    : sortKey
    ? [...filteredMachines].sort((a, b) => {
        const va = (a[sortKey] ?? '').toString().toLowerCase()
        const vb = (b[sortKey] ?? '').toString().toLowerCase()
        const cmp = va.localeCompare(vb, undefined, { numeric: true })
        return sortDir === 'asc' ? cmp : -cmp
      })
    : filteredMachines

  const statCounts = {
    deployed:  machines.filter(m => m.status === 'deployed').length,
    deploying: machines.filter(m => m.status === 'deploying').length,
    failed:    machines.filter(m => m.status === 'failed').length,
    pending:   machines.filter(m => m.status === 'pending').length,
    aTraiter:  machines.filter(m => resteATraiter(m, maintenant) !== null).length,
  }

  // ── Rendu ───────────────────────────────────────────────────────────────────

  return (
    <div className="min-h-screen text-slate-100 font-sans antialiased">
      <Toaster position="top-right" theme="dark" richColors closeButton duration={4000} />

      {/* ── En-tête ────────────────────────────────────────────────────────── */}
      <header className="osiris-header sticky top-0 z-10 backdrop-blur-sm border-b border-slate-800/60">
        {/* ── Barre supérieure ─────────────────────────────────────────── */}
        <div className="max-w-[1600px] mx-auto px-6 py-3 flex items-center justify-between">
          <div className="flex items-center gap-6">
            <div className="osiris-logo-shine flex items-center gap-2.5">
              <IcoOsiris cls="w-8 h-6 text-blue-500" />
              <span className="text-lg font-black tracking-[0.22em] text-white uppercase select-none">Osiris</span>
            </div>
            <div className="hidden sm:flex items-center gap-2 text-[11px] text-slate-600 border-l border-slate-800 pl-5">
              <span className={`inline-block w-1.5 h-1.5 rounded-full flex-shrink-0 ${error ? 'bg-red-500' : 'bg-emerald-500 animate-pulse osiris-live-dot'}`} />
              {error ? 'API hors ligne' : loading ? 'Connexion…' : 'Connecté'}
              {versionOsiris && <span className="text-slate-500" title="Version d'OSIRIS installée (voir NOTES-DE-VERSION.md)">· version {versionOsiris}</span>}
              {resumeEtat && gravite(resumeEtat) !== 'ok' && (
                auth.role === 'admin'
                  ? <button type="button" onClick={() => { setActiveTab('admin'); setAdminSubTab('etat') }}
                      className={`flex items-center gap-1.5 hover:underline cursor-pointer ${gravite(resumeEtat) === 'echec' ? 'text-red-300' : 'text-amber-300'}`}
                      title="Ouvrir l'état d'OSIRIS">
                      <span className={`w-1.5 h-1.5 rounded-[1px] ${gravite(resumeEtat) === 'echec' ? 'bg-red-500' : 'bg-amber-400'}`} />
                      OSIRIS : {phraseResume(resumeEtat)}
                    </button>
                  : <span className={`flex items-center gap-1.5 ${gravite(resumeEtat) === 'echec' ? 'text-red-300' : 'text-amber-300'}`}
                      title="Le serveur OSIRIS signale un problème : prévenir son administrateur.">
                      <span className={`w-1.5 h-1.5 rounded-[1px] ${gravite(resumeEtat) === 'echec' ? 'bg-red-500' : 'bg-amber-400'}`} />
                      OSIRIS : {phraseResume(resumeEtat)}
                    </span>
              )}
            </div>
          </div>
          <div className="flex items-center gap-3">
            <span className="text-xs text-slate-500 hidden sm:block">{auth.email}</span>
            <button
              onClick={() => { const next: Theme = theme === 'dark' ? 'light' : 'dark'; setTheme(next); applyTheme(next) }}
              className="osiris-action-btn"
              title={theme === 'dark' ? 'Passer en thème clair' : 'Passer en thème sombre'}>
              {theme === 'dark' ? <IcoSun /> : <IcoMoon />}
            </button>
            <button onClick={() => setShowSettingsModal(true)} className="osiris-action-btn" title="Paramètres du compte"><IcoGear /></button>
            <button onClick={() => setAuth(null)} className="osiris-btn-ghost text-xs">Déconnexion</button>
          </div>
        </div>
        {/* ── Onglets ──────────────────────────────────────────────────── */}
        <div className="max-w-[1600px] mx-auto px-6 flex items-center gap-0 border-t border-slate-800/40 overflow-x-auto">
          {([
            { id: 'machines'       as const, label: 'Machines',        adminOnly: false },
            { id: 'dashboard'      as const, label: 'En ce moment',     adminOnly: false },
            { id: 'admin'          as const, label: 'Administration',   adminOnly: true  },
            { id: 'infrastructure' as const, label: 'Infrastructure',   adminOnly: true  },
            { id: 'journal'        as const, label: 'Journal',          adminOnly: true  },
          ]).filter(t => !t.adminOnly || auth.role === 'admin').map(tab => (
            <button key={tab.id} onClick={() => setActiveTab(tab.id)}
              className={`flex-shrink-0 whitespace-nowrap px-5 py-2.5 text-xs font-semibold tracking-wide border-b-2 transition-colors cursor-pointer ${
                activeTab === tab.id
                  ? 'border-blue-500 text-blue-400'
                  : 'border-transparent text-slate-600 hover:text-slate-300 hover:border-slate-600'
              }`}>
              {tab.label}
            </button>
          ))}
        </div>
      </header>

      <div className="max-w-[1600px] mx-auto px-6 py-8 space-y-8">

        {/* ── Onglet Administration ────────────────────────────────────────── */}
        {activeTab === 'admin' && auth.role === 'admin' && (
          <div className="space-y-6">

            {/* Barre de sous-onglets Administration */}
            <div className="flex items-end gap-x-8 gap-y-2 flex-wrap border-b border-slate-800/60">
              {ADMIN_GROUPES.map(g => (
                <div key={g.titre} role="group" aria-label={g.titre}>
                  <p className="text-[11px] font-medium text-slate-500 px-4 mb-0.5">{g.titre}</p>
                  <div className="flex items-center gap-1 flex-wrap">
                    {g.onglets.map(st => (
                      <button key={st.id} onClick={() => setAdminSubTab(st.id)} aria-pressed={adminSubTab === st.id}
                        className={`flex-shrink-0 whitespace-nowrap px-4 py-2 text-xs font-semibold border-b-2 -mb-px transition-colors cursor-pointer ${
                          adminSubTab === st.id ? 'border-blue-500 text-blue-400' : 'border-transparent text-slate-500 hover:text-slate-200 hover:border-slate-600'
                        }`}>
                        {st.label}
                      </button>
                    ))}
                  </div>
                </div>
              ))}
            </div>

            {/* État du serveur (services, sauvegardes, disque…) */}
            {adminSubTab === 'etat' && <EtatOsiris token={auth.token} onLu={lireResumeEtat} />}

            {/* Réglages du serveur (Zabbix, GLPI, adresse HTTPS) */}
            {adminSubTab === 'reglages' && <ReglagesServeur token={auth.token} />}

            {/* Organisations */}
            {adminSubTab === 'orgs' && (
              <OrganisationsSection token={auth.token} orgs={orgs} onChange={() => fetchOrgs(auth.token)} />
            )}

            {/* Utilisateurs */}
            {adminSubTab === 'users' && (
            <div className="osiris-table-wrap p-5 space-y-4">
              <h2 className="text-sm font-semibold text-slate-500">Utilisateurs</h2>
              <ul className="space-y-1">
                {users.map(u => (
                  <li key={u.id} className="flex items-center justify-between text-sm py-1 border-b border-slate-800/50">
                    <span className="text-white">{u.email}</span>
                    <div className="flex items-center gap-3">
                      <span className={`osiris-os-badge ${u.role === 'admin' ? 'osiris-os-badge--windows' : 'osiris-os-badge--ubuntu'}`}>{u.role}</span>
                      {u.email !== auth.email && (
                        <button onClick={() => handleDeleteUser(u.id)} className="osiris-action-btn osiris-action-btn--danger" title="Supprimer"><IcoX /></button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
              <form onSubmit={handleCreateUser} className="space-y-2 pt-2">
                <input required type="email" placeholder="Email" value={newUserEmail} onChange={e => setNewUserEmail(e.target.value)} className="osiris-input text-xs w-full" />
                <input required type="password" placeholder="Mot de passe" value={newUserPass} onChange={e => setNewUserPass(e.target.value)} className="osiris-input text-xs w-full" />
                <div className="flex gap-2">
                  <select value={newUserRole} onChange={e => setNewUserRole(e.target.value)} className="osiris-input text-xs flex-1">
                    <option value="technician">Technicien</option>
                    <option value="admin">Admin</option>
                  </select>
                  <button type="submit" className="osiris-btn text-xs px-3 flex-shrink-0">+</button>
                </div>
              </form>
            </div>
            )}

            {/* Catalogue d'applications : recherche, groupes, Windows et Linux */}
            {adminSubTab === 'apps' && (
              <CatalogueApplications apps={apps} token={auth.token} onChange={() => fetchApps(auth.token)}
                onPatch={handlePatchApp} onDelete={handleDeleteApp} />
            )}

            {/* Profils de déploiement (liste + création + modales) */}
            {adminSubTab === 'profiles' && (
            <ProfilesSection
              token={auth.token}
              profiles={profiles}
              apps={apps}
              domainConfigs={domainConfigs}
              organizations={orgs}
              onProfilesChanged={() => fetchProfiles(auth.token)}
            />
            )}

            {/* Images OS */}
            {adminSubTab === 'images' && (
            <div className="osiris-table-wrap p-5 space-y-4">
              <h2 className="text-sm font-semibold text-slate-500">Images OS</h2>

              <div className="space-y-2">
                {images.length === 0 && <p className="text-slate-500 text-xs">Aucune image téléchargée</p>}
                {images.map(img => {
                  const s = IMAGE_STATUS[img.status] ?? IMAGE_STATUS.queued
                  const inProgress = ['downloading', 'extracting'].includes(img.status)
                  return (
                    <div key={img.id} className="py-2 px-3 border border-slate-800/60 rounded space-y-1.5">
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <span className="text-white text-sm font-medium truncate">{img.name}</span>
                          <span className={`osiris-os-badge osiris-os-badge--${img.os} flex-shrink-0`}>{img.os}</span>
                          <span className={`inline-block border rounded px-2 py-0.5 text-xs font-mono flex-shrink-0 ${s.badge} font-medium`}>
                            {s.label}{inProgress ? ` ${img.progress}%` : ''}
                          </span>
                        </div>
                        <button onClick={() => handleDeleteImage(img.id)} className="osiris-action-btn osiris-action-btn--danger flex-shrink-0" title="Supprimer"><IcoX /></button>
                      </div>
                      {inProgress && (
                        <div className="h-1 bg-slate-800 rounded-full overflow-hidden">
                          <div className={`h-full rounded-full transition-all duration-500 ${s.bar}`} style={{ width: `${img.progress}%` }} />
                        </div>
                      )}
                      <p className="text-[10px] font-mono text-slate-700">{img.nfs_path || '—'}</p>
                      {img.status === 'failed' && img.error && (
                        <p className="text-[10px] font-mono text-red-500 truncate" title={img.error}>{img.error}</p>
                      )}
                    </div>
                  )
                })}
              </div>

              <form onSubmit={handleCreateImage} className="space-y-2 pt-2 border-t border-slate-800/50">
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                  <input required placeholder="Nom  (ex : Ubuntu 24.04 LTS)" value={newImage.name} onChange={e => setNewImage({ ...newImage, name: e.target.value })} className="osiris-input text-xs sm:col-span-2" />
                  <input required placeholder="Version  (ex : 24.04)" value={newImage.version} onChange={e => setNewImage({ ...newImage, version: e.target.value })} className="osiris-input text-xs font-mono" />
                  <select value={newImage.os} onChange={e => setNewImage({ ...newImage, os: e.target.value })} className="osiris-input text-xs">
                    <option value="ubuntu">Ubuntu</option>
                    <option value="debian">Debian</option>
                    <option value="windows">Windows</option>
                  </select>
                </div>
                {newImage.os === 'windows' && (
                  <input placeholder="Nom du .wim sur le partage (ex : server2022.wim) — optionnel, vide = install.wim" value={newImage.wim_name} onChange={e => setNewImage({ ...newImage, wim_name: e.target.value })} className="osiris-input text-xs font-mono w-full" />
                )}
                <div className="flex gap-2">
                  <input required placeholder="URL ISO  (https://...)" value={newImage.iso_url} onChange={e => setNewImage({ ...newImage, iso_url: e.target.value })} className="osiris-input text-xs font-mono flex-1 min-w-0" />
                  <button type="submit" className="osiris-btn text-xs flex-shrink-0">↓ Télécharger</button>
                </div>
              </form>
            </div>
            )}

          </div>
        )}

        {/* ── Onglet Tableau de bord ───────────────────────────────────────── */}
        {activeTab === 'dashboard' && (
          <DashboardTab token={auth.token} liveEvents={liveEvents} onOuvrirFiche={openDetail} />
        )}

        {/* ── Onglet Infrastructure ────────────────────────────────────────── */}
        {activeTab === 'infrastructure' && auth.role === 'admin' && (
          <div className="space-y-6">
            <InfrastructureTab
              token={auth.token}
              hypervisors={hypervisors}
              onRefreshHypervisors={() => fetchHypervisors(auth.token)}
            />
            <SitesSection token={auth.token} />
          </div>
        )}

        {/* ── Onglet Journal ───────────────────────────────────────────────── */}
        {activeTab === 'journal' && auth.role === 'admin' && (
          <JournalTab token={auth.token} onUnauthorized={() => setAuth(null)}
            nomDe={mac => machines.find(m => m.mac === mac)?.hostname} onOuvrirFiche={openDetail} />
        )}

        {/* ── Domaines AD (dans onglet Admin, section separee) ─────────────── */}
        {activeTab === 'admin' && auth.role === 'admin' && adminSubTab === 'domains' && (
          <div className="osiris-table-wrap p-5 space-y-3">
            <h2 className="text-sm font-semibold text-slate-500">Domaines AD par organisation</h2>
            <p className="text-[10px] text-slate-600">Configurez les credentials AD au niveau de l'organisation. Les profils peuvent utiliser ces configs au lieu de saisir le domaine manuellement.</p>
            {domainConfigs.length > 0 && (
              <div className="space-y-1">
                {domainConfigs.map((dc) => (
                  <div key={dc.id} className={`flex items-center justify-between py-1.5 px-3 border rounded text-xs ${editingDcId === dc.id ? 'border-blue-700/70 bg-blue-950/20' : 'border-slate-800/60'}`}>
                    <div>
                      <span className="text-white font-medium">{dc.name}</span>
                      <span className="text-slate-500 ml-3 font-mono">{dc.domain}</span>
                      {dc.join_user && <span className="text-slate-600 ml-2">({dc.join_user})</span>}
                      {dc.default_ou && <span className="text-slate-700 ml-2 font-mono text-[9px]">{dc.default_ou}</span>}
                      {dc.wifi_ssid && <span className="text-slate-700 ml-2 font-mono text-[9px]">WiFi {dc.wifi_ssid}</span>}
                      {dc.linux_sudo_group && <span className="text-slate-700 ml-2 font-mono text-[9px]">sudo Linux {dc.linux_sudo_group}</span>}
                      {dc.linux_docker_group && <span className="text-slate-700 ml-2 font-mono text-[9px]">Docker {dc.linux_docker_group}</span>}
                    </div>
                    <div className="flex items-center gap-1.5">
                      <button onClick={() => startEditDomainConfig(dc)} className="osiris-action-btn" title="Modifier"><IcoPencil /></button>
                      <button onClick={() => fetch(`${API_URL}/domain-configs/${dc.id}`, { method: 'DELETE', headers: authHeader(auth.token) }).then(r => lireReponse(r, 'Suppression refusée')).then(() => { fetchDomainConfigs(auth.token); if (editingDcId === dc.id) cancelEditDomainConfig(); toast.success('Configuration AD supprimée') }).catch((e: Error) => toast.error(e.message))} className="osiris-action-btn osiris-action-btn--danger" title="Supprimer"><IcoX /></button>
                    </div>
                  </div>
                ))}
              </div>
            )}
            {editingDcId !== null && (
              <p className="text-[10px] text-blue-400 font-mono">Édition de « {newDomainConfig.name} » — laissez les mots de passe vides pour les conserver.</p>
            )}
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 pt-2 border-t border-slate-800/40">
              <select value={newDomainConfig.organization_id} onChange={e => setNewDomainConfig({...newDomainConfig, organization_id: parseInt(e.target.value)})} disabled={editingDcId !== null} className="osiris-input text-xs disabled:opacity-50">
                <option value={0}>-- Organisation --</option>
                {orgs.map(o => <option key={o.id} value={o.id}>{o.name}</option>)}
              </select>
              <input placeholder="Nom (ex: Siege principal)" value={newDomainConfig.name} onChange={e => setNewDomainConfig({...newDomainConfig, name: e.target.value})} className="osiris-input text-xs font-mono" />
              <input placeholder="Domaine (ex: corp.local)" value={newDomainConfig.domain} onChange={e => setNewDomainConfig({...newDomainConfig, domain: e.target.value})} className="osiris-input text-xs font-mono" />
              <input placeholder="Compte jonction AD" value={newDomainConfig.join_user} onChange={e => setNewDomainConfig({...newDomainConfig, join_user: e.target.value})} className="osiris-input text-xs font-mono" />
              <input type="password" placeholder={editingDcId !== null ? 'Mot de passe jonction (inchangé)' : 'Mot de passe jonction'} value={newDomainConfig.join_password} onChange={e => setNewDomainConfig({...newDomainConfig, join_password: e.target.value})} className="osiris-input text-xs font-mono" />
              <input placeholder="OU par défaut (optionnel)" value={newDomainConfig.default_ou} onChange={e => setNewDomainConfig({...newDomainConfig, default_ou: e.target.value})} className="osiris-input text-xs font-mono" />
              <input placeholder="SSID WiFi (optionnel)" value={newDomainConfig.wifi_ssid} onChange={e => setNewDomainConfig({...newDomainConfig, wifi_ssid: e.target.value})} className="osiris-input text-xs font-mono" />
              <input type="password" placeholder={editingDcId !== null ? 'Mot de passe WiFi (inchangé)' : 'Mot de passe WiFi'} value={newDomainConfig.wifi_password} onChange={e => setNewDomainConfig({...newDomainConfig, wifi_password: e.target.value})} className="osiris-input text-xs font-mono" />
              <input placeholder="Groupe AD sudo sur postes Linux (vide = aucun)" title="Seul ce groupe AD aura sudo (avec mot de passe) sur les postes Ubuntu joints. Vide : personne du domaine, pas même les Domain Admins." value={newDomainConfig.linux_sudo_group} onChange={e => setNewDomainConfig({...newDomainConfig, linux_sudo_group: e.target.value})} className="osiris-input text-xs font-mono" />
              <input placeholder="Groupe AD Docker sur postes Linux (vide = root seul)" title="Accès à Docker = root sur la machine : dérogation. Seul ce groupe AD pourra utiliser Docker sur les postes Ubuntu joints." value={newDomainConfig.linux_docker_group} onChange={e => setNewDomainConfig({...newDomainConfig, linux_docker_group: e.target.value})} className="osiris-input text-xs font-mono" />
              <div className={`flex gap-2 col-span-2 ${editingDcId !== null ? 'sm:col-span-3' : 'sm:col-span-1'}`}>
                <button onClick={submitDomainConfig} className="osiris-btn text-xs flex-1">{editingDcId !== null ? 'Enregistrer' : 'Ajouter'}</button>
                {editingDcId !== null && (
                  <button onClick={cancelEditDomainConfig} className="osiris-btn-ghost text-xs">Annuler</button>
                )}
              </div>
            </div>
          </div>
        )}

        {/* ── Tunnels VPN clients (dans onglet Admin, section separee) ──────── */}
        {activeTab === 'admin' && auth.role === 'admin' && adminSubTab === 'vpn' && (
          <div className="osiris-table-wrap p-5 space-y-3">
            <h2 className="text-sm font-semibold text-slate-500">Tunnels VPN clients</h2>
            <p className="text-[10px] text-slate-600">Un tunnel OpenVPN par client, à ouvrir le temps des déploiements : il se connecte avec un compte sur le pare-feu du client, et se referme seul à l'échéance ou quand plus aucune machine de l'organisation ne se déploie. OSIRIS route automatiquement les machines vers le bon domaine AD (DNS split-horizon + route classless).</p>
            {vpnTunnels.length > 0 && (
              <div className="space-y-1">
                {vpnTunnels.map((t) => {
                  const orgName = orgs.find(o => o.id === t.organization_id)?.name ?? `Org #${t.organization_id}`
                  const ouvert = t.status === 'active'
                  const statusColor = ouvert ? 'text-emerald-400' : t.status === 'failed' ? 'text-red-400' : 'text-slate-500'
                  const heure = (iso: string | null) => iso ? new Date(iso).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' }) : ''
                  const jour = (iso: string | null) => iso ? new Date(iso).toLocaleDateString('fr-FR', { day: '2-digit', month: '2-digit' }) : ''
                  const raisons: Record<string, string> = {
                    expiree: 'durée écoulée', inactif: `aucun déploiement depuis ${t.inactivite_min} min`,
                    manuel: 'fermé à la main', hors_osiris: 'arrêté hors OSIRIS',
                    refuse: 'connexion refusée par le pare-feu',
                  }
                  const duree = dureeTunnel[t.id] ?? 4
                  const action = (chemin: string, corps: object | null, succes: string) => {
                    setApplyingTunnelId(t.id)
                    fetch(`${API_URL}/vpn-tunnels/${t.id}/${chemin}`, {
                      method: 'POST',
                      headers: { ...authHeader(auth.token), 'Content-Type': 'application/json' },
                      body: corps ? JSON.stringify(corps) : undefined,
                    })
                      .then(r => lireReponse<{ connexion?: string } | null>(r, 'Action sur le tunnel refusée'))
                      .then((rep) => {
                        fetchVpnTunnels(auth.token)
                        // Lancé mais pas encore connecté au bout de 25 s : ne pas crier victoire.
                        if (rep?.connexion === 'en_cours') toast.warning(
                          "Tunnel lancé, mais la connexion n'est pas encore confirmée (pare-feu lent ou injoignable). Rafraîchir dans une minute : s'il repasse en « échec », la connexion a été refusée.")
                        else toast.success(succes)
                      })
                      .catch((e) => toast.error(e.message))
                      .finally(() => setApplyingTunnelId(null))
                  }
                  return (
                    <div key={t.id} className="flex items-center justify-between py-1.5 px-3 border border-slate-800/60 rounded text-xs">
                      <div>
                        <span className="text-white font-medium">{t.name}</span>
                        <span className="text-slate-500 ml-3">{orgName}</span>
                        {t.route_cidr && <span className="text-slate-600 ml-2 font-mono text-[9px]">{t.route_cidr}</span>}
                        {t.remote_dns && <span className="text-slate-700 ml-2 font-mono text-[9px]">DNS {t.remote_dns}</span>}
                        {t.requires_totp && <span className="ml-2 text-[9px] text-amber-400">TOTP requis</span>}
                        {ouvert
                          ? <span className={`ml-3 text-[9px] ${statusColor}`}>ouvert jusqu'à {heure(t.expires_at)}</span>
                          : <span className={`ml-3 text-[9px] ${statusColor}`}>
                              {t.status === 'failed' ? 'échec' : 'fermé'}
                              {t.closed_at && t.close_reason && ` le ${jour(t.closed_at)} à ${heure(t.closed_at)} (${raisons[t.close_reason] ?? t.close_reason})`}
                            </span>}
                        {!t.enabled && <span className="ml-2 text-[9px] text-slate-700">(désactivé)</span>}
                      </div>
                      <div className="flex items-center gap-1.5">
                        {ouvert ? (
                          <>
                            <button disabled={applyingTunnelId === t.id} onClick={() => action('extend', { heures: 1 }, 'Session prolongée d\'une heure')}
                              title="Repousse la fermeture d'une heure, sans couper ni redemander de code TOTP"
                              className="osiris-btn text-[10px] px-2 py-1">+1 h</button>
                            <button disabled={applyingTunnelId === t.id} onClick={() => action('close', null, 'Tunnel fermé')}
                              className="osiris-btn text-[10px] px-2 py-1">Fermer</button>
                          </>
                        ) : (
                          <>
                            <select value={duree} onChange={e => setDureeTunnel({ ...dureeTunnel, [t.id]: parseInt(e.target.value) })}
                              title={`Le tunnel se ferme seul à l'échéance, ou plus tôt après ${t.inactivite_min} min sans déploiement dans l'organisation`}
                              className="osiris-input text-[10px] py-0.5">
                              {t.durees_heures.map(h => <option key={h} value={h}>{h} h</option>)}
                            </select>
                            <button
                              disabled={applyingTunnelId === t.id}
                              onClick={() => {
                                let totp_code: string | null = null
                                if (t.requires_totp) {
                                  totp_code = window.prompt(`Code TOTP actuel pour "${t.name}" (jamais stocké, utilisé une seule fois) :`)
                                  if (!totp_code) return
                                }
                                action('apply', { totp_code, duree_heures: duree }, `Tunnel ouvert pour ${duree} h`)
                              }}
                              className="osiris-btn text-[10px] px-2 py-1"
                            >{applyingTunnelId === t.id ? '...' : 'Ouvrir'}</button>
                          </>
                        )}
                        <button onClick={() => fetch(`${API_URL}/vpn-tunnels/${t.id}`, { method: 'DELETE', headers: authHeader(auth.token) }).then(async r => { if (r.ok) { fetchVpnTunnels(auth.token); toast.success('Tunnel supprimé') } else { toast.error((await r.json()).detail || 'Erreur') } })} className="osiris-action-btn osiris-action-btn--danger"><IcoX /></button>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 pt-2 border-t border-slate-800/40">
              <select value={newVpnTunnel.organization_id} onChange={e => setNewVpnTunnel({...newVpnTunnel, organization_id: parseInt(e.target.value)})} className="osiris-input text-xs">
                <option value={0}>-- Organisation --</option>
                {orgs.map(o => <option key={o.id} value={o.id}>{o.name}</option>)}
              </select>
              <input placeholder="Nom (ex: Tunnel Acme)" value={newVpnTunnel.name} onChange={e => setNewVpnTunnel({...newVpnTunnel, name: e.target.value})} className="osiris-input text-xs font-mono" />
              <input placeholder="DNS interne client (ex: 192.0.2.53)" value={newVpnTunnel.remote_dns} onChange={e => setNewVpnTunnel({...newVpnTunnel, remote_dns: e.target.value})} className="osiris-input text-xs font-mono" />
              <input placeholder="Réseau client (ex: 10.8.0.0/16)" value={newVpnTunnel.route_cidr} onChange={e => setNewVpnTunnel({...newVpnTunnel, route_cidr: e.target.value})} className="osiris-input text-xs font-mono" />
              <input placeholder="Utilisateur auth-user-pass" value={newVpnTunnel.vpn_username} onChange={e => setNewVpnTunnel({...newVpnTunnel, vpn_username: e.target.value})} className="osiris-input text-xs font-mono" />
              <input type="password" placeholder="Mot de passe auth-user-pass" value={newVpnTunnel.vpn_password} onChange={e => setNewVpnTunnel({...newVpnTunnel, vpn_password: e.target.value})} className="osiris-input text-xs font-mono" />
              <label className="flex items-center gap-1.5 text-[10px] text-slate-400">
                <input type="checkbox" checked={newVpnTunnel.requires_totp} onChange={e => setNewVpnTunnel({...newVpnTunnel, requires_totp: e.target.checked})} />
                Code TOTP requis à chaque application (jamais stocké)
              </label>
              <textarea placeholder="Contenu du fichier .ovpn (avec certificats inline)" value={newVpnTunnel.ovpn_config} onChange={e => setNewVpnTunnel({...newVpnTunnel, ovpn_config: e.target.value})} rows={4} className="osiris-input text-xs font-mono col-span-2 sm:col-span-3" />
              <button onClick={() => {
                if (!newVpnTunnel.organization_id || !newVpnTunnel.name || !newVpnTunnel.ovpn_config) { toast.error('Organisation, nom et fichier .ovpn requis'); return }
                fetch(`${API_URL}/vpn-tunnels`, { method: 'POST', headers: { ...authHeader(auth.token), 'Content-Type': 'application/json' }, body: JSON.stringify(newVpnTunnel) })
                  .then(async r => { if (r.ok) { fetchVpnTunnels(auth.token); setNewVpnTunnel({ organization_id: 0, name: '', ovpn_config: '', remote_dns: '', route_cidr: '', vpn_username: '', vpn_password: '', requires_totp: false, enabled: true }); toast.success('Tunnel VPN ajouté') } else { toast.error((await r.json()).detail || 'Erreur') } })
                  .catch(() => toast.error('Erreur'))
              }} className="osiris-btn text-xs col-span-2 sm:col-span-1">Ajouter</button>
            </div>
          </div>
        )}

        {/* ── Onglet Capture ───────────────────────────────────────────────── */}
        {activeTab === 'admin' && auth.role === 'admin' && adminSubTab === 'capture' && (
          <CaptureTab token={auth.token} machines={machines} refreshSignal={captureRefresh} />
        )}

        {/* ── Onglet Drivers ───────────────────────────────────────────────── */}
        {activeTab === 'admin' && auth.role === 'admin' && adminSubTab === 'drivers' && (
          <DriversTab token={auth.token} />
        )}

        {/* ── Onglet Machines ──────────────────────────────────────────────── */}
        {activeTab === 'machines' && <>
        <div className="space-y-3">
          <div className="flex items-center justify-between gap-4 flex-wrap">
            <div className="flex items-baseline gap-3">
              <h1 className="text-xl font-bold tracking-tight text-white">Parc de déploiement</h1>
              {!loading && !error && (
                <span className="text-xs text-slate-600">
                  {filteredMachines.length !== machines.length
                    ? `${filteredMachines.length} / ${machines.length}`
                    : machines.length} machine{machines.length !== 1 ? 's' : ''}
                </span>
              )}
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              {/* Une seule action pleine (tour UX M4) : enregistrer un PC. Le CSV,
                  rare, passe dans un menu ; la VM, en contour. */}
              <MenuBouton
                etiquette={<>{csvImporting ? 'Import…' : 'CSV'} <IcoChevDown /></>}
                titre="Importer ou exporter la liste des machines"
                classeBouton="osiris-btn-contour text-xs"
                actions={[
                  { libelle: 'Importer un fichier CSV…', desactive: csvImporting, onClick: () => {
                    if (localStorage.getItem('osiris_csv_hint_ok')) csvFileRef.current?.click()
                    else setShowCsvHint(true)
                  } },
                  { libelle: 'Exporter la liste en CSV', onClick: exporterCsv },
                ]}
              />
              <input ref={csvFileRef} type="file" accept=".csv,text/csv" className="hidden" onChange={handleCsvImport} disabled={csvImporting} />
              <button onClick={openCreate} className="osiris-btn text-xs">+ Enregistrer un PC</button>
              {/* Créer une VM est une action du quotidien, pas un réglage : elle vivait
                  sous la liste des hyperviseurs, dans la page d'infrastructure, où
                  personne ne la cherche. Réservée aux admins, comme côté serveur. */}
              {auth.role === 'admin' && hypervisors.length > 0 && (
                <button onClick={() => setShowVmCreate(true)} className="osiris-btn-contour text-xs">+ Créer une VM</button>
              )}
            </div>
          </div>
          {/* Filtres (tour UX M7) : les états en puces de comptage cliquables, la
              recherche et le client à côté ; OS, type, profil et date derrière
              « Plus de filtres », ouvert d'office dès que l'un d'eux est actif. */}
          {(() => {
            const secondaires = [osFilter, typeFilter, profilFilter, dateFilter].filter(Boolean).length
            const ouverts = plusDeFiltres || secondaires > 0
            const puces: { id: string; libelle: string; n: number; ton?: string }[] = [
              { id: '', libelle: 'Toutes', n: machines.length },
              { id: 'aTraiter', libelle: 'À traiter', n: statCounts.aTraiter, ton: 'attention' },
              { id: 'deploying', libelle: 'En cours', n: statCounts.deploying },
              { id: 'failed', libelle: 'Échecs', n: statCounts.failed, ton: 'echec' },
              { id: 'pending', libelle: 'En attente', n: statCounts.pending },
              { id: 'deployed', libelle: 'Déployées', n: statCounts.deployed },
            ]
            const active = aTraiterFilter ? 'aTraiter' : statusFilter
            const choisir = (id: string) => {
              if (id === 'aTraiter') { setStatusFilter(''); setATraiterFilter(f => !f) }
              else { setATraiterFilter(false); setStatusFilter(f => (f === id ? '' : id)) }
            }
            return (
              <>
                <div className="flex items-center gap-2 flex-wrap">
                  {puces.filter(p => p.id === '' || p.n > 0).map(p => (
                    <button key={p.id || 'toutes'} type="button" onClick={() => choisir(p.id)} aria-pressed={active === p.id}
                      className={`osiris-puce${p.ton ? ' osiris-puce--' + p.ton : ''}`}
                      title={p.id === 'aTraiter' ? 'En échec, VM sans nouvelles depuis 30 min, déploiement bloqué depuis 2 h, ou tests en échec (hors accès internet)' : undefined}>
                      {p.libelle} <b>{p.n}</b>
                    </button>
                  ))}
                  <div className="flex items-center gap-2 flex-wrap ml-auto">
                    <div className="relative">
                      <span className="absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-600 pointer-events-none"><IcoSearch cls="w-3 h-3" /></span>
                      <input type="text" placeholder="Rechercher…" value={search} aria-label="Rechercher une machine"
                        onChange={e => setSearch(e.target.value)}
                        className="osiris-input text-xs pl-7 w-40" />
                    </div>
                    <select value={selectedOrg ?? ''} aria-label="Client" onChange={(e) => setSelectedOrg(e.target.value ? Number(e.target.value) : null)} className="osiris-input text-xs w-44">
                      <option value="">Tous les clients</option>
                      {orgs.map(o => <option key={o.id} value={o.id}>{o.name}</option>)}
                    </select>
                    <button type="button" onClick={() => setPlusDeFiltres(o => !o)} aria-expanded={ouverts}
                      className="osiris-btn-contour text-xs">
                      Plus de filtres{secondaires ? ` (${secondaires})` : ''} {ouverts ? <IcoChevUp /> : <IcoChevDown />}
                    </button>
                    {hasActiveFilter && (
                      <button onClick={resetFilters} className="osiris-btn-ghost text-xs px-2">Effacer</button>
                    )}
                  </div>
                </div>
                {ouverts && (
                  <div className="flex items-center gap-2 flex-wrap">
                    <select value={osFilter} aria-label="Système" onChange={e => setOsFilter(e.target.value)} className="osiris-input text-xs w-36">
                      <option value="">Tous les OS</option>
                      <option value="windows">Windows</option>
                      <option value="ubuntu">Ubuntu</option>
                      <option value="debian">Debian</option>
                    </select>
                    <select value={typeFilter} aria-label="Type de machine" onChange={e => setTypeFilter(e.target.value)} className="osiris-input text-xs w-44">
                      <option value="">Physiques et VM</option>
                      <option value="physique">Physiques</option>
                      <option value="vm">VM</option>
                      {hypervisors.map(h => <option key={h.id} value={`hv:${h.id}`}>VM · {h.name}</option>)}
                    </select>
                    <select value={profilFilter} aria-label="Profil" onChange={e => setProfilFilter(e.target.value)} className="osiris-input text-xs w-52">
                      <option value="">Tous les profils</option>
                      <option value="aucun">Sans profil</option>
                      {profiles.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
                    </select>
                    <select value={dateFilter} aria-label="Date de déploiement" onChange={e => setDateFilter(e.target.value)} className="osiris-input text-xs w-60">
                      <option value="">Déployées : toutes dates</option>
                      <option value="jour">Déployées aujourd'hui</option>
                      <option value="semaine">Déployées cette semaine</option>
                      <option value="mois">Déployées ce mois-ci</option>
                      <option value="ancien">Déployées il y a plus d'un mois</option>
                      <option value="jamais">Jamais déployées</option>
                    </select>
                  </div>
                )}
              </>
            )
          })()}
        </div>

        {/* ── Tableau des machines ─────────────────────────────────────────── */}
        {loading && (
          <div className="osiris-table-wrap">
            <SkeletonRows count={8} cols={6} />
          </div>
        )}
        {error && <div className="border-l-2 border-red-700 pl-4 py-2"><p className="text-red-400 text-sm font-mono">{error}</p></div>}

        {selectedMacs.size > 0 && (
          <div className="flex items-center gap-3 px-4 py-2.5 bg-blue-950/40 border border-blue-800/40 rounded text-xs">
            <span className="text-blue-300 font-semibold">{selectedMacs.size} machine{selectedMacs.size > 1 ? 's' : ''} sélectionnée{selectedMacs.size > 1 ? 's' : ''}</span>
            <button onClick={handleBatchRedeploy} className="osiris-btn text-xs">Redéployer</button>
            <button onClick={() => setSelectedMacs(new Set())} className="osiris-btn-ghost text-xs ml-auto">Désélectionner</button>
          </div>
        )}

        {!loading && !error && (
          <div className="osiris-table-wrap max-lg:overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-slate-800/80">
                  <th className="osiris-table-sticky-th px-4 py-3 w-8">
                    <input type="checkbox"
                      checked={selectedMacs.size === filteredMachines.length && filteredMachines.length > 0}
                      ref={el => { if (el) el.indeterminate = selectedMacs.size > 0 && selectedMacs.size < filteredMachines.length }}
                      onChange={toggleSelectAll}
                      className="accent-blue-500 cursor-pointer" />
                  </th>
                  {([
                    { label: "Nom d'hôte",   key: 'hostname' as const },
                    { label: "Adresse MAC",  key: 'mac'      as const },
                    { label: "Client",       key: 'client'   as const },
                    { label: "OS",           key: 'os'       as const },
                    { label: "État",         key: 'status'   as const },
                    { label: "Actions", key: null },
                  ]).map(col => (
                    <th key={col.label} className="osiris-table-sticky-th text-left px-4 py-3 text-xs font-semibold text-slate-400 whitespace-nowrap">
                      {col.key ? (
                        <button
                          onClick={() => toggleSort(col.key!)}
                          className={`inline-flex items-center gap-1 transition-colors cursor-pointer hover:text-slate-300 ${sortKey === col.key ? 'text-slate-300' : ''} font-medium`}
                          title={`Trier par ${col.label}`}
                        >
                          {col.label}
                          <span className="text-[8px] w-2 inline-block">{sortKey === col.key ? (sortDir === 'asc' ? '▲' : '▼') : ''}</span>
                        </button>
                      ) : col.label}
                      {col.key === 'status' && (
                        <button
                          onClick={() => toggleSort('date')}
                          className={`ml-3 inline-flex items-center gap-1 transition-colors cursor-pointer hover:text-slate-300 ${sortKey === 'date' ? 'text-slate-300' : ''} font-medium`}
                          title="Trier par date de déploiement (plus récent d'abord)"
                        >
                          Date
                          <span className="text-[8px] w-2 inline-block">{sortKey === 'date' ? (sortDir === 'desc' ? '▼' : '▲') : ''}</span>
                        </button>
                      )}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {filteredMachines.length === 0 ? (
                  <tr><td colSpan={7} className="px-4 py-16 text-center text-slate-500 text-xs">
                    {machines.length === 0 ? 'Aucune machine enregistrée' : 'Aucun résultat pour cette recherche'}
                  </td></tr>
                ) : sortedMachines.map((machine, i) => (
                  <React.Fragment key={machine.id}>
                  {/* Ligne entière cliquable pour ouvrir la fiche (tour UX M5) ; les
                      cases et boutons arrêtent le clic pour ne pas l'ouvrir en plus. */}
                  <tr onClick={() => openDetail(machine.mac)}
                    onContextMenu={e => { e.preventDefault(); setMenuLigne({ x: e.clientX, y: e.clientY, machine }) }}
                    className={`osiris-row osiris-row--cliquable osiris-row-in transition-colors ${selectedMacs.has(machine.mac) ? 'bg-blue-950/20' : ''}`} style={{ animationDelay: `${Math.min(i, 18) * 40}ms` }}>
                    <td className="px-4 py-2 w-8" onClick={e => e.stopPropagation()}>
                      <input type="checkbox" checked={selectedMacs.has(machine.mac)} onChange={() => toggleSelect(machine.mac)} className="accent-blue-500 cursor-pointer" aria-label={`Sélectionner ${machine.hostname}`} />
                    </td>
                    <td className="px-4 py-2">
                      <button type="button" onClick={e => { e.stopPropagation(); openDetail(machine.mac) }}
                        className="font-mono font-semibold text-white hover:underline cursor-pointer text-left">{machine.hostname}</button>
                      {profileName(machine.profile_id) && (
                        <span className="block text-[11px] text-slate-500 mt-0.5">{profileName(machine.profile_id)}</span>
                      )}
                    </td>
                    <td className="px-4 py-2 font-mono text-xs tracking-wider text-slate-500">
                      {machine.mac.match(/.{1,2}/g)?.join(':').toUpperCase()}
                    </td>
                    <td className="px-4 py-2 text-xs text-slate-300">
                      {orgName(machine.organization_id) !== '—' ? orgName(machine.organization_id) : (machine.client || '—')}
                      {machine.client && machine.organization_id && machine.client !== orgName(machine.organization_id) && (
                        <span className="block text-[11px] text-slate-500">{machine.client}</span>
                      )}
                    </td>
                    <td className="px-4 py-2">
                      <span className={`osiris-os-badge osiris-os-badge--${machine.os}`}>
                        {machine.os === 'windows' ? 'Windows' : machine.os === 'ubuntu' ? 'Ubuntu' : machine.os === 'debian' ? 'Debian' : machine.os}
                      </span>
                      {machine.proxmox_vm_id ? (
                        <span className="ml-1 inline-block border border-purple-700/60 text-purple-400 rounded px-1.5 py-0.5 text-xs font-mono font-medium" title={`VMID ${machine.proxmox_vm_id} · ${machine.proxmox_node}`}>VM</span>
                      ) : null}
                    </td>
                    <td className="px-4 py-2">
                      {/* Une pastille + une ligne de détail (tour UX M2, etatLigne.ts). */}
                      {(() => {
                        const e = etatLigne(machine, maintenant)
                        const acq = machine.acquittement
                        return (
                          <>
                            <span className={`osiris-pastille osiris-pastille--${e.ton}`}>{e.libelle}</span>
                            {e.progression !== null && (
                              <div className="mt-1 w-28 h-1 bg-slate-800 rounded-full overflow-hidden">
                                {e.progression > 0
                                  ? <div className="h-full bg-blue-500 rounded-full transition-all duration-500" style={{ width: `${e.progression}%` }} />
                                  : <div className="h-full bg-blue-500 rounded-full animate-pulse w-full opacity-40" />}
                              </div>
                            )}
                            {(e.detail || e.date || e.acquitte) && (
                              <span className="block text-[11px] text-slate-500 mt-1 leading-snug">
                                {e.detail && <span className={e.ton === 'attention' ? 'text-amber-400' : ''}>{e.detail}</span>}
                                {e.detail && e.date && ' · '}
                                {e.date}
                                {e.acquitte && acq && (
                                  <span className="text-emerald-600" title={`Vu par ${acq.par}${acq.le ? ' le ' + new Date(acq.le).toLocaleString('fr-FR') : ''}${acq.note ? ' — ' + acq.note : ''}`}> · vu ✓</span>
                                )}
                                {e.raisonOuverte && (
                                  <button onClick={ev => { ev.stopPropagation(); setNoteAcquittement(''); setAAcquitter({ mac: machine.mac, hostname: machine.hostname, raison: e.raisonOuverte! }) }}
                                    className="ml-1.5 px-1.5 rounded border border-amber-700 text-amber-400 hover:text-emerald-400 hover:border-emerald-700 cursor-pointer"
                                    title="J'ai vu ce souci : le retirer de « À traiter » (il reviendra s'il change ou au redéploiement)">✓ Vu</button>
                                )}
                              </span>
                            )}
                          </>
                        )
                      })()}
                    </td>
                    <td className="px-4 py-2" onClick={e => e.stopPropagation()}>
                      {/* Modifier reste visible ; le reste, nommé, dans « ⋯ » (tour UX M5).
                          Redéployer avait l'icône d'« actualiser » : la plus destructrice des
                          actions avait l'air de la plus anodine. */}
                      <div className="flex items-center gap-1">
                        <button onClick={() => openEdit(machine)} className="osiris-action-btn" title="Modifier la fiche" aria-label={`Modifier ${machine.hostname}`}><IcoPencil /></button>
                        {copiable(machine) && (
                          <button onClick={() => openCopie(machine)} className="osiris-action-btn" title="Copier la fiche (même modèle, nouveau PC)" aria-label={`Copier la fiche de ${machine.hostname}`}><IcoCopy /></button>
                        )}
                        <MenuBouton
                          etiquette={redeployingMac === machine.mac ? '…' : '⋯'}
                          titre="Autres actions (aussi au clic droit sur la ligne)"
                          nom={`Autres actions pour ${machine.hostname}`}
                          classeBouton="osiris-action-btn text-base leading-none px-2"
                          actions={actionsLigne(machine)}
                        />
                      </div>
                    </td>
                  </tr>
                  </React.Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
        </>}
      </div>

      {/* ── Panneau latéral : détails machine ─────────────────────────────── */}
      {detailMac && (() => {
        const machine = machines.find(m => m.mac === detailMac)
        if (!machine) return null
        const hv = machine.hypervisor_id ? hypervisors.find(h => h.id === machine.hypervisor_id) : undefined
        const consoleUrl = hv && machine.proxmox_vm_id ? `${hv.url}/?console=kvm&novnc=1&vmid=${machine.proxmox_vm_id}&node=${machine.proxmox_node}` : ''
        return (
          <MachineDetailPanel
            key={detailMac}
            machine={machine}
            token={auth.token}
            isAdmin={auth.role === 'admin'}
            profileName={profileName(machine.profile_id)}
            deployLog={deployLogs[machine.mac] ?? []}
            onDownloadLog={() => downloadDeployLogs(machine.mac)}
            history={machineHistory[machine.mac] ?? []}
            bitlocker={bitlockerData[machine.mac]}
            onFetchBitlockerKey={() => fetchBitlockerKey(machine.mac)}
            lapsPassword={lapsData[machine.mac]}
            onFetchLapsPassword={() => fetchLapsPassword(machine.mac)}
            onSaveUserName={(name) => fetch(`${API_URL}/machines/${machine.mac}`, { method: 'PATCH', headers: { ...authHeader(auth.token), 'Content-Type': 'application/json' }, body: JSON.stringify({ user_name: name }) }).then(r => lireReponse(r, 'Enregistrement refusé')).then(() => fetchAll(auth.token)).catch((e: Error) => toast.error(e.message))}
            onSaveUserEmail={(email) => fetch(`${API_URL}/machines/${machine.mac}`, { method: 'PATCH', headers: { ...authHeader(auth.token), 'Content-Type': 'application/json' }, body: JSON.stringify({ user_email: email }) }).then(r => lireReponse(r, 'Enregistrement refusé')).then(() => fetchAll(auth.token)).catch((e: Error) => toast.error(e.message))}
            onSaveNotes={(notes) => saveNotes(machine.mac, notes)}
            onClose={() => setDetailMac(null)}
            onMaterielRemplace={nouvelle => {
              // La fiche change de clé : on la renomme tout de suite dans la liste
              // (sinon le panneau se fermerait faute de la retrouver), puis on relit.
              setMachines(prev => prev.map(m => m.mac === detailMac
                ? { ...m, mac: nouvelle, hw_serial: '', hw_model: '', hw_cpu: '', hw_ram_gb: 0, hw_disk_gb: 0, hw_disk_type: '', driver_pack_id: null }
                : m))
              openDetail(nouvelle)
              fetchAll(auth.token, selectedOrg)
            }}
            onStatutForce={() => { openDetail(machine.mac); fetchAll(auth.token, selectedOrg) }}
            onAdressageModifie={() => { openDetail(machine.mac); fetchAll(auth.token, selectedOrg) }}
            clientName={machine.organization_id ? orgName(machine.organization_id) : (machine.client || null)}
            onModifier={() => { setDetailMac(null); openEdit(machine) }}
            onCopier={copiable(machine) ? () => { setDetailMac(null); openCopie(machine) } : undefined}
            onRedeployer={machine.status === 'deployed' || machine.status === 'failed' ? () => handleRedeploy(machine) : undefined}
            redeploiementEnCours={redeployingMac === machine.mac}
            vm={machine.proxmox_vm_id ? {
              consoleUrl,
              powerState: vmPowerState[machine.mac] ?? null,
              powerLoading: !!vmPowerLoading[machine.mac],
              onRefreshStatus: () => fetchVmStatus(machine.mac),
              onPower: (action: string) => handleVmPower(machine.mac, action),
              snapshots,
              snapshotsLoading,
              snapshotCreating,
              newSnapName,
              newSnapDesc,
              onNewSnapNameChange: setNewSnapName,
              onNewSnapDescChange: setNewSnapDesc,
              onCreateSnapshot: () => handleCreateSnapshot(machine.mac),
              onDeleteSnapshot: (name: string) => handleDeleteSnapshot(machine.mac, name),
              onRollback: (name: string) => handleRollback(machine.mac, name),
            } : undefined}
          />
        )
      })()}

      {/* ── Modale : changement de mot de passe ──────────────────────────── */}
      {showSettingsModal && (
        <SettingsModal token={auth.token} onClose={() => setShowSettingsModal(false)} />
      )}

      {/* ── Modale : acquitter un souci ──────────────────────────────────── */}
      {aAcquitter && (
        <div className="osiris-overlay" {...fermerSiClicDehors(() => setAAcquitter(null))}>
          <div className="osiris-modal w-full max-w-md">
            <div className="osiris-modal-header">
              <span className="text-sm font-semibold">Acquitter — {aAcquitter.hostname}</span>
              <button onClick={() => setAAcquitter(null)} className="text-slate-600 hover:text-slate-300 cursor-pointer transition-colors p-1"><IcoX cls="w-4 h-4" /></button>
            </div>
            <form className="p-6 space-y-4" onSubmit={e => { e.preventDefault(); acquitter() }}>
              <p className="text-xs text-amber-400">{aAcquitter.raison}</p>
              <p className="text-[11px] text-slate-500">
                La machine sort de « À traiter ». Elle y revient d'elle-même si le souci change
                (autre test en échec, déploiement bloqué…) ou si elle est redéployée.
              </p>
              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-slate-400">Note (facultatif)</label>
                <input autoFocus className="osiris-input w-full" maxLength={2000}
                  placeholder="ex. WithSecure installé à la main"
                  value={noteAcquittement} onChange={e => setNoteAcquittement(e.target.value)} />
              </div>
              <div className="flex justify-end gap-2">
                <button type="button" onClick={() => setAAcquitter(null)} className="osiris-btn-ghost">Annuler</button>
                <button type="submit" className="osiris-btn">Acquitter</button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* ── Modale : aide import CSV ─────────────────────────────────────── */}
      {showCsvHint && (
        <div className="osiris-overlay" {...fermerSiClicDehors(() => setShowCsvHint(false))}>
          <div className="osiris-modal w-full max-w-lg">
            <div className="osiris-modal-header">
              <span className="text-sm font-semibold">Import CSV - format attendu</span>
              <button onClick={() => setShowCsvHint(false)} className="osiris-action-btn"><IcoX /></button>
            </div>
            <div className="p-5 space-y-4">
              <p className="text-xs text-slate-400">Le fichier CSV doit avoir une ligne d'en-tete avec les colonnes suivantes :</p>
              <pre className="text-[11px] bg-slate-950 border border-slate-800 rounded px-4 py-3 text-emerald-400 font-mono overflow-x-auto leading-relaxed">{`mac,hostname,client,os,profile_name
aa:bb:cc:dd:ee:ff,PC-DUPONT,Acme Corp,windows,Windows -- par defaut
11:22:33:44:55:66,SRV-LINUX,Acme Corp,ubuntu,Ubuntu -- par defaut
aa:bb:cc:11:22:33,PC-MARTIN,Autre Client,debian,`}</pre>
              <ul className="text-xs text-slate-500 space-y-1">
                <li><span className="font-mono text-slate-300">mac</span> - adresse MAC (avec ou sans separateurs : ou -)</li>
                <li><span className="font-mono text-slate-300">hostname</span> - nom de la machine</li>
                <li><span className="font-mono text-slate-300">client</span> - nom du client / site</li>
                <li><span className="font-mono text-slate-300">os</span> - <span className="font-mono">ubuntu</span>, <span className="font-mono">windows</span> ou <span className="font-mono">debian</span></li>
                <li><span className="font-mono text-slate-300">profile_name</span> - nom exact d'un profil existant (optionnel, laisser vide si aucun)</li>
              </ul>
              <p className="text-xs text-slate-600">Les machines déjà enregistrées (même MAC) sont ignorées sans message.</p>
              <label className="flex items-center gap-2 text-xs text-slate-500 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={csvHintDismiss}
                  onChange={e => setCsvHintDismiss(e.target.checked)}
                  className="accent-blue-500"
                />
                J'ai compris, ne plus afficher ce message
              </label>
            </div>
            <div className="px-5 pb-5 flex justify-end gap-2">
              <button onClick={() => setShowCsvHint(false)} className="osiris-btn-ghost text-xs">Annuler</button>
              <button
                onClick={() => {
                  if (csvHintDismiss) localStorage.setItem('osiris_csv_hint_ok', '1')
                  setShowCsvHint(false)
                  setTimeout(() => csvFileRef.current?.click(), 50)
                }}
                className="osiris-btn text-xs"
              >
                Choisir un fichier
              </button>
            </div>
          </div>
        </div>
      )}


      {/* ── Modale : création de VM ──────────────────────────────────────── */}
      {/* Pas de fermeture au clic à côté : le formulaire est long, un clic égaré
          ne doit pas coûter toute la saisie. On ferme par la croix ou Annuler. */}
      {showVmCreate && auth && (
        <div className="osiris-overlay">
          <div className="osiris-modal" style={{ maxWidth: '760px' }}>
            <div className="osiris-modal-header">
              <h2 className="text-sm font-semibold text-white">Nouvelle VM</h2>
              <button onClick={() => setShowVmCreate(false)} className="text-slate-600 hover:text-slate-300 cursor-pointer transition-colors p-1"><IcoX cls="w-4 h-4" /></button>
            </div>
            <CreationVm token={auth.token} hypervisors={hypervisors} profiles={profiles}
              organizations={orgs} selectedOrg={selectedOrg}
              onVmCreated={() => fetchAll(auth.token, selectedOrg)}
              onClose={() => setShowVmCreate(false)} />
          </div>
        </div>
      )}

      {/* ── Modale : enregistrement / édition ─────────────────────────────── */}
      {isModalOpen && (
        <div className="osiris-overlay" {...fermerSiClicDehors(closeModal)}>
          <div className="osiris-modal">
            <div className="osiris-modal-header">
              <h2 className="text-sm font-semibold text-white">
                {editingMac ? 'Modifier la machine' : 'Nouvel enregistrement iPXE'}
              </h2>
              <button onClick={closeModal} className="text-slate-600 hover:text-slate-300 cursor-pointer transition-colors p-1"><IcoX cls="w-4 h-4" /></button>
            </div>
            {submitError && <div className="mx-6 mt-4 border-l-2 border-red-700 pl-3 py-1"><p className="text-red-400 text-xs font-mono">{submitError}</p></div>}
            <form onSubmit={handleSubmit} className="p-6 space-y-4">
              {copieDe && !editingMac && (
                <p className="text-xs text-sky-400">Copie de <span className="font-mono">{copieDe}</span> : renseignez la MAC et le numéro de série du nouveau PC, et vérifiez le nom proposé.</p>
              )}
              {brouillonRepris && (
                <p className="text-xs text-amber-400">Saisie précédente reprise : elle avait été gardée à la fermeture.</p>
              )}
              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-slate-400">
                  Adresse MAC du PC {editingMac && <span className="text-slate-700 normal-case">(non modifiable)</span>}
                </label>
                <input required type="text" placeholder="00:11:22:AA:BB:CC"
                  value={formData.mac} onChange={(e) => setFormData({ ...formData, mac: e.target.value })}
                  disabled={!!editingMac} className={`osiris-input font-mono ${editingMac ? 'opacity-40 cursor-not-allowed' : ''}`} />
                <p className="text-[10px] text-slate-600 leading-relaxed">
                  Identité permanente du poste. Si vous déployez via un adaptateur USB, mettez ici la
                  MAC de la <strong>machine</strong>, pas celle de l'adaptateur.
                </p>
                {editingMac && formData.hypervisor_id == null && (
                  <p className="text-[10px] text-slate-500 leading-relaxed">
                    PC remplacé par un autre ? Bouton <strong>« Remplacer le matériel… »</strong> sur sa fiche.
                  </p>
                )}
              </div>
              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-slate-400">
                  Adresse MAC de l'adaptateur <span className="text-slate-700 normal-case">(facultatif)</span>
                </label>
                <input type="text" placeholder="00:E0:4C:68:06:36"
                  value={formData.deploy_mac ?? ''} onChange={(e) => setFormData({ ...formData, deploy_mac: e.target.value })}
                  className="osiris-input font-mono" />
                <p className="text-[10px] text-slate-600 leading-relaxed">
                  À renseigner uniquement si vous déployez avec un dongle USB-Ethernet. OSIRIS
                  l'<strong>oublie automatiquement</strong> en fin de déploiement : le dongle
                  redevient utilisable sur une autre machine. Vider le champ le libère tout de suite.
                </p>
              </div>
              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-slate-400">
                  Numéro de série <span className="text-slate-700 normal-case">(recommandé)</span>
                </label>
                <input type="text" placeholder="5CD1234ABC"
                  value={formData.hw_serial ?? ''} onChange={(e) => setFormData({ ...formData, hw_serial: e.target.value })}
                  className="osiris-input font-mono" />
                <p className="text-[10px] text-slate-600 leading-relaxed">
                  Identité stable de la machine (étiquette / BIOS). Indispensable pour les portables
                  sans port RJ45 : avec un adaptateur USB, la MAC vue au démarrage réseau n'est pas
                  celle de la machine. WinPE s'identifie en priorité par ce numéro.
                </p>
              </div>
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-1.5">
                  <label className="block text-xs font-semibold text-slate-400">Nom d'hôte</label>
                  <input required type="text" placeholder="PC-PROD-01"
                    value={formData.hostname} onChange={(e) => setFormData({ ...formData, hostname: e.target.value })}
                    className="osiris-input font-mono" />
                </div>
                <div className="space-y-1.5">
                  <label className="block text-xs font-semibold text-slate-400">OS cible</label>
                  <select value={formData.os} onChange={(e) => setFormData({ ...formData, os: e.target.value, ou: '' })} className="osiris-input">
                    <option value="windows">Windows</option>
                    <option value="ubuntu">Ubuntu</option>
                    <option value="debian">Debian</option>
                  </select>
                </div>
              </div>
              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-slate-400">
                  Profil de déploiement
                </label>
                <select value={formData.profile_id ?? ''} onChange={(e) => setFormData({ ...formData, profile_id: e.target.value ? Number(e.target.value) : null })} className="osiris-input">
                  <option value="">{profilParDefaut(profiles, formData.os) ? `Par défaut : ${profilParDefaut(profiles, formData.os)!.name}` : 'Aucun profil pour cet OS'}</option>
                  {profiles.filter(p => p.os === formData.os).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
                </select>
                <ResumeProfil resume={(profiles.find(p => p.id === formData.profile_id) ?? profilParDefaut(profiles, formData.os))?.resume} physique />
              </div>
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-1.5">
                  <label className="block text-xs font-semibold text-slate-400">Client <span className="text-slate-700 normal-case font-normal">(optionnel)</span></label>
                  <input type="text" placeholder="Acme Corp."
                    value={formData.client} onChange={(e) => setFormData({ ...formData, client: e.target.value })}
                    className="osiris-input" />
                </div>
                <div className="space-y-1.5">
                  <label className="block text-xs font-semibold text-slate-400">Organisation</label>
                  <select value={formData.organization_id ?? ''} onChange={(e) => setFormData({ ...formData, organization_id: e.target.value ? Number(e.target.value) : null })} className="osiris-input">
                    <option value="">— Sans organisation —</option>
                    {orgs.map(o => <option key={o.id} value={o.id}>{o.name}</option>)}
                  </select>
                </div>
              </div>
              {formData.os === 'windows' && (
                <div className="space-y-1.5">
                  <label className="block text-xs font-semibold text-slate-400">Chemin OU Active Directory <span className="text-slate-700 normal-case font-normal">(optionnel — uniquement si jonction AD)</span></label>
                  <input type="text" placeholder="OU=Workstations,DC=acme,DC=local (vide = conteneur par défaut)"
                    value={formData.ou} onChange={(e) => setFormData({ ...formData, ou: e.target.value })}
                    className="osiris-input font-mono text-xs" />
                </div>
              )}
              {formData.os === 'windows' && (
                <div className="space-y-1.5">
                  <label className="block text-xs font-semibold text-slate-400">
                    Pack de drivers
                    <span className="ml-1 text-slate-700 normal-case font-normal">(optionnel — laisser sur automatique dans la plupart des cas)</span>
                  </label>
                  {/* La valeur vide ne veut plus dire « tout le dossier » : depuis le
                      repli par nom commercial, OSIRIS résout seul le pack (identifiant
                      matériel, puis modèle) et ne déverse le dossier entier qu'en
                      dernier recours. Le libellé disait l'inverse et a fait douter. */}
                  <select value={formData.driver_pack_id ?? ''} onChange={(e) => setFormData({ ...formData, driver_pack_id: e.target.value ? Number(e.target.value) : null })} className="osiris-input text-xs">
                    <option value="">— Choix automatique (identifiant matériel, puis modèle) —</option>
                    {driverPacks.map((p) => <option key={p.id} value={p.id}>{p.vendor.toUpperCase()} · {p.model} [{p.os_code}]</option>)}
                  </select>
                  {driverPacks.length === 0 && <p className="text-[10px] text-slate-600">Aucun pack téléchargé — va dans l'onglet Drivers pour en télécharger un.</p>}
                </div>
              )}
              {/* Adressage déclaré d'une VM : la fiche seulement, jamais la VM (cf. AdressageVm).
                  Envoyé seulement s'il a changé (PATCH des seuls champs modifiés). */}
              {editingMac && formData.hypervisor_id != null && (
                <div className="space-y-1.5">
                  <label className="block text-xs font-semibold text-slate-400">
                    Adressage déclaré de la VM
                  </label>
                  <input type="text" placeholder="Adresse/préfixe (ex : 192.0.2.60/24) — vide = DHCP"
                    value={formData.ip_cidr ?? ''} onChange={e => setFormData({ ...formData, ip_cidr: e.target.value })}
                    className="osiris-input font-mono text-xs" />
                  <div className="flex gap-2">
                    <input type="text" placeholder="Passerelle" value={formData.gateway ?? ''}
                      onChange={e => setFormData({ ...formData, gateway: e.target.value })}
                      className="osiris-input font-mono text-xs flex-1 min-w-0" />
                    <input type="text" placeholder="DNS (séparés par ,)" value={formData.dns_servers ?? ''}
                      onChange={e => setFormData({ ...formData, dns_servers: e.target.value })}
                      className="osiris-input font-mono text-xs flex-1 min-w-0" />
                  </div>
                  <p className="text-[10px] text-amber-400/90 leading-relaxed">
                    Met à jour la fiche OSIRIS seulement : la VM n'est pas modifiée, ni maintenant ni au
                    redéploiement (son adresse ne lui est donnée qu'à la création). Pour changer l'adresse de
                    la VM, faites-le dans la VM, puis reportez-la ici. Si la VM est supervisée, l'hôte Zabbix suit.
                  </p>
                </div>
              )}
              <div className="space-y-1.5 pt-1">
                <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
                  <input type="checkbox" checked={formData.supervised ?? true}
                    onChange={e => setFormData({ ...formData, supervised: e.target.checked })}
                    className="accent-blue-500" />
                  Superviser cette machine (agent Zabbix)
                </label>
                <p className="text-[10px] text-slate-600 leading-relaxed">
                  {(() => {
                    // L'hyperviseur l'emporte : le collecteur dépend du site où la
                    // machine tourne, pas du client à qui elle appartient.
                    const org = orgs.find(o => o.id === formData.organization_id)
                    const hv  = hypervisors.find(h => h.id === formData.hypervisor_id)
                    if (hv?.zabbix_server) return `Agent en mode actif vers ${hv.zabbix_server} (TCP 10051), le collecteur de ${hv.name}.`
                    if (org?.zabbix_server) return `Agent en mode actif vers ${org.zabbix_server} (TCP 10051).`
                    if (!org) return "L'agent n'est installé que si un collecteur Zabbix est déclaré, sur l'hyperviseur ou sur l'organisation de la machine — aucun des deux n'en a."
                    return `${org.name} n'a pas de collecteur Zabbix : à renseigner sur son hyperviseur, ou dans Administration › Organisations.`
                  })()}
                </p>
              </div>
              <div className="flex items-center justify-end gap-3 pt-2">
                {aDesModifications(formData, formSnapshot) && (
                  <button type="button" onClick={viderFormulaire} className="osiris-btn-contour osiris-btn-contour--danger mr-auto">
                    {editingMac ? 'Annuler mes modifications' : 'Vider le formulaire'}
                  </button>
                )}
                <button type="button" onClick={closeModal} className="osiris-btn-ghost">Fermer</button>
                <button type="submit" className="osiris-btn">{editingMac ? 'Enregistrer les modifications' : 'Enregistrer'}</button>
              </div>
            </form>
          </div>
        </div>
      )}

      {menuLigne && (
        <MenuFlottant x={menuLigne.x} y={menuLigne.y} actions={actionsLigne(menuLigne.machine)}
          onFermer={() => setMenuLigne(null)} />
      )}

      {/* ── Modale : confirmation redéploiement ───────────────────────────── */}
      {redeployCible && (
        <ConfirmationRedeploiement
          machine={redeployCible}
          nomOrganisation={redeployCible.organization_id ? orgs.find(o => o.id === redeployCible.organization_id)?.name : undefined}
          onAnnuler={() => setRedeployCible(null)}
          onConfirmer={confirmerRedeploiement}
        />
      )}

      {/* ── Modale : confirmation suppression ─────────────────────────────── */}
      {deletingMac && (
        <div className="osiris-overlay">
          <div className="osiris-modal osiris-modal--danger">
            <div className="osiris-modal-header" style={{ borderBottomColor: 'rgba(185,28,28,0.25)' }}>
              <h2 className="text-sm font-semibold text-red-400">Confirmer la suppression</h2>
            </div>
            <div className="p-6 space-y-5">
              <p className="text-sm text-slate-400">
                La machine <span className="font-mono text-white">{machines.find(m => m.mac === deletingMac)?.hostname ?? deletingMac}</span> sera définitivement supprimée.
              </p>
              <p className="text-xs text-slate-600">Cette action est <span className="text-red-400 font-semibold">irréversible</span>.</p>
              {/* Nommer le VRAI hyperviseur : ce libellé disait « Proxmox » en dur, y
                  compris devant une VM vSphere — sur une action irréversible, c'est
                  le pire endroit pour laisser croire qu'on parle d'une autre machine. */}
              {(() => {
                const cible = machines.find(m => m.mac === deletingMac)
                if (!cible?.proxmox_vm_id) return null
                const hv = cible.hypervisor_id ? hypervisors.find(h => h.id === cible.hypervisor_id) : undefined
                return (
                  <label className="flex items-center gap-2 text-xs text-red-400 cursor-pointer">
                    <input type="checkbox" checked={deleteDestroyVm} onChange={e => setDeleteDestroyVm(e.target.checked)} className="accent-red-500" />
                    Supprimer aussi la VM sur {hv ? hv.name : "l'hyperviseur"} (VMID {cible.proxmox_vm_id})
                  </label>
                )
              })()}
              <SectionZabbix
                etat={zabbixEtat}
                hostname={machines.find(m => m.mac === deletingMac)?.hostname ?? deletingMac}
                choix={choixEffectif(zabbixChoisi, deleteDestroyVm)}
                onChoix={setZabbixChoisi}
              />
              <div className="flex gap-3 justify-end">
                <button onClick={fermerSuppression} className="osiris-btn-ghost">Annuler</button>
                <button onClick={() => handleDelete(deletingMac!)} className="osiris-btn osiris-btn--danger">Supprimer</button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ── Modale : mot de passe one-time ────────────────────────────────── */}
      {oneTimePassword && (
        <div className="osiris-overlay">
          <div className="osiris-modal osiris-modal--amber">
            <div className="osiris-modal-header" style={{ borderBottomColor: 'rgba(180,100,0,0.25)' }}>
              <div className="flex items-center gap-2.5">
                <span className="inline-block w-2 h-2 bg-amber-500 rounded-full animate-pulse flex-shrink-0" />
                <h2 className="text-sm font-semibold text-amber-400">Mot de passe — noter maintenant</h2>
              </div>
            </div>
            <div className="p-6 space-y-5">
              <p className="text-sm text-slate-400">Machine : <span className="font-mono text-white">{oneTimePassword.hostname}</span></p>
              <p className="text-xs text-slate-600 leading-relaxed">
                Ce mot de passe ne sera <span className="text-amber-500 font-semibold">jamais réaffiché</span>. C'est le seul accès local à cette machine.
              </p>
              <div className="osiris-password-box">
                <p className="text-xs font-mono text-slate-400 mb-2 font-medium">mot de passe</p>
                <p className="font-mono text-amber-300 text-base break-all select-all cursor-text leading-relaxed">{oneTimePassword.password}</p>
              </div>
              <button onClick={() => { setOneTimePassword(null); fetchAll(auth.token, selectedOrg) }}
                className="w-full py-2.5 bg-amber-500 hover:bg-amber-400 text-black font-semibold text-xs rounded transition-colors cursor-pointer">
                J'ai noté ce mot de passe
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
