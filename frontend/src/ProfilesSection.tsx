// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import React, { useState } from 'react'
import { toast } from 'sonner'
import type { Profile, Application, WimFile, DomainConfig, Organization } from './types'
import { authHeader } from './types'
import { lireReponse } from './api'
import { IcoX, IcoPencil, IcoCopy } from './icons'
import { LogoApplication } from './appIcons'
import { ResumeProfil } from './ResumeProfil'
import { compteSaisiDansLeProfil, ficheDuProfil, libelleFiche } from './profilAd'
import { fermerSiClicDehors } from './clicDehors'

const API_URL = import.meta.env.VITE_API_URL ?? ''

const EMPTY_PROFILE: Partial<Profile> = { os: 'ubuntu', name: '', locale: 'fr_FR.UTF-8', keyboard: 'fr', timezone: 'Europe/Paris', default_user: 'osiris', extra_packages: '', join_domain: true, domain: 'entreprise.local', domain_join_user: '', domain_join_password: '', win_image: '', win_index: 6, enable_bitlocker: true, bitlocker_pin: false, network_drives: '[]', printers: '[]', post_script: '', tv_suffix: '', app_ids: '', laps_rotation_days: 0, machine_type: 'workstation', ssh_authorized_keys: '', ntp_servers: '', apt_mirror: '', apt_proxy: '', withsecure_profile_id: '', glpi_tag: '' }

interface ProfilesSectionProps {
  token: string
  profiles: Profile[]
  apps: Application[]
  domainConfigs: DomainConfig[]
  organizations: Organization[]
  onProfilesChanged: () => void
}

// Avertissement affiché quand une golden image est choisie : OSIRIS réinstalle quand même via winget
// les apps cochées ci-dessous (aucune vérification de ce qui est déjà dans l'image), donc ça peut faire
// perdre le bénéfice de vitesse de la golden image si les mêmes apps y sont déjà. Choix explicite de
// l'admin (bouton), jamais d'effacement automatique/silencieux de sa sélection.
function GoldenImageWarning({ winImage, hasSelectedApps, onClearApps }: { winImage: string; hasSelectedApps: boolean; onClearApps: () => void }) {
  if (!winImage.trim()) return null
  return (
    <div className="rounded border border-amber-800/50 bg-amber-950/20 px-3 py-2 flex items-center gap-3 flex-wrap">
      <p className="text-[10px] text-amber-400 flex-1 min-w-[220px]">
        Golden image sélectionnée ({winImage}) — vérifiez que les applications cochées ci-dessous n'y sont pas déjà incluses : elles seront réinstallées via winget quand même.
      </p>
      {hasSelectedApps && (
        <button type="button" onClick={onClearApps} className="osiris-btn-ghost text-[10px] text-amber-400 border border-amber-800/60 rounded px-2 py-1 flex-shrink-0">
          Vider la sélection d'apps
        </button>
      )}
    </div>
  )
}

// Ce que la fiche Domaine AD liée apporte au profil, à la place des champs qu'elle rend inutiles.
function FicheAdLiee({ fiche, className }: { fiche: DomainConfig; className: string }) {
  return (
    <p className={`text-[10px] text-slate-500 self-center ${className}`}>
      Domaine <span className="font-mono text-slate-300">{fiche.domain}</span>
      {fiche.join_user
        ? <> · compte <span className="font-mono text-slate-300">{fiche.join_user}</span> — géré dans Domaines AD</>
        : <> · la fiche n'a pas de compte de jonction : saisissez-le ci-dessous</>}
    </p>
  )
}

// Grille de cartes pour le sélecteur d'applications, réutilisée pour la création et l'édition de profil.
/** Politique WithSecure du profil. Proposée seulement quand une appli à licence
 *  d'organisation est cochée : la clé désigne le client et vient de sa fiche,
 *  le profil ne choisit que la politique (Bureau, Direction…). */
function PolitiqueWithSecure({ apps, selected, value, onChange }: {
  apps: Application[]; selected: Set<string>; value: string; onChange: (v: string) => void
}) {
  if (!apps.some(a => a.licence_org && selected.has(String(a.id)))) return null
  return (
    <label className="block text-[10px] text-slate-500 space-y-0.5">
      ID de profil WithSecure — vide = celui de l'organisation ; la clé reste celle de l'organisation
      <input value={value} inputMode="numeric" placeholder="ex : 12345678" onChange={e => onChange(e.target.value)}
        className="osiris-input text-xs font-mono w-full sm:w-64" />
    </label>
  )
}

/** Postes seulement : l'agent GLPI n'est posé que sur eux. */
function EtiquetteGlpi({ machineType, value, onChange }: {
  machineType: string | undefined; value: string; onChange: (v: string) => void
}) {
  if (machineType === 'server') return null
  return (
    <label className="block text-[10px] text-slate-500 space-y-0.5">
      Étiquette GLPI — vide = celle de l'organisation ; à remplir quand ce profil va dans une autre entité GLPI
      <input value={value} placeholder="ex : orion-sud" autoComplete="off" spellCheck={false} onChange={e => onChange(e.target.value)}
        className="osiris-input text-xs font-mono w-full sm:w-64" />
    </label>
  )
}

function AppGrid({ apps, selected, onToggle }: { apps: Application[]; selected: Set<string>; onToggle: (id: number) => void }) {
  return (
    <div className="grid grid-cols-4 sm:grid-cols-5 gap-2">
      {apps.map(a => {
        const on = selected.has(String(a.id))
        return (
          <button key={a.id} type="button" onClick={() => onToggle(a.id)} title={a.name}
            className={`osiris-app-card ${on ? 'osiris-app-card--selected' : ''}`}>
            <LogoApplication nom={a.name} cls="w-6 h-6" />
            <span className="osiris-app-card-name">{a.name}</span>
          </button>
        )
      })}
    </div>
  )
}

/** Un champ du formulaire : son libellé AU-DESSUS (tour UX A1 : plusieurs champs
 *  n'avaient qu'un exemple grisé pour libellé, ou rien : « 2 · 2048 · 20 · 0 »). */
function Champ({ libelle, aide, children, large }: { libelle: string; aide?: string; children: React.ReactNode; large?: boolean }) {
  return (
    <label className={`block space-y-1 ${large ? 'sm:col-span-2' : ''}`}>
      <span className="block text-xs font-medium text-slate-400">{libelle}</span>
      {children}
      {aide && <span className="block text-[11px] text-slate-500 leading-snug">{aide}</span>}
    </label>
  )
}

function Section({ titre, children }: { titre: string; children: React.ReactNode }) {
  return (
    <fieldset className="space-y-3 pt-4 border-t border-slate-800/50 first:border-t-0 first:pt-0">
      <legend className="text-sm font-semibold text-slate-200 mb-1">{titre}</legend>
      {children}
    </fieldset>
  )
}

/**
 * LE formulaire de profil, pour créer comme pour modifier. Il y en avait deux,
 * qui avaient dérivé : la création proposait langue, clavier, fuseau, compte
 * local et paquets que la modification ne permettait plus de changer, et la
 * création n'étiquetait presque rien (tour UX A1, 04/12).
 */
function FormulaireProfil({ profil, maj, edition, apps, domainConfigs, organizations, onParcourirWim }: {
  profil: Partial<Profile>
  maj: (patch: Partial<Profile>) => void
  edition: boolean
  apps: Application[]
  domainConfigs: DomainConfig[]
  organizations: Organization[]
  onParcourirWim: () => void
}) {
  const os = profil.os ?? 'ubuntu'
  const linux = os === 'ubuntu' || os === 'debian'
  const drives: { letter: string; path: string }[] = (() => { try { return JSON.parse(profil.network_drives || '[]') } catch { return [] } })()
  const printers: string[] = (() => { try { return JSON.parse(profil.printers || '[]') } catch { return [] } })()
  const eligible = apps.filter(a => os === 'windows' ? (a.winget_id || a.installer_file) : a.apt_package)
  const selected = new Set((profil.app_ids ?? '').split(',').filter(Boolean))
  const toggle = (id: number) => {
    const n = new Set(selected)
    if (n.has(String(id))) n.delete(String(id)); else n.add(String(id))
    maj({ app_ids: Array.from(n).join(',') })
  }
  const fiche = profil.join_domain ? ficheDuProfil(profil.domain_config_id, domainConfigs) : undefined
  return (
    <div className="space-y-5">
      <Section titre="Général">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <Champ libelle="Nom du profil">
            <input required className="osiris-input text-xs w-full" value={profil.name ?? ''} onChange={e => maj({ name: e.target.value })} />
          </Champ>
          <Champ libelle="Système" aide="Décide dans quelles listes ce profil apparaît.">
            <select className="osiris-input text-xs w-full" value={os} onChange={e => maj({ os: e.target.value })}>
              <option value="ubuntu">Ubuntu</option>
              <option value="debian">Debian</option>
              <option value="windows">Windows</option>
            </select>
          </Champ>
          {linux && (
            <Champ libelle="Type de machine">
              <select className="osiris-input text-xs w-full" value={profil.machine_type ?? 'workstation'} onChange={e => maj({ machine_type: e.target.value })}>
                <option value="workstation">Poste de travail</option>
                <option value="server">Serveur</option>
              </select>
            </Champ>
          )}
          <Champ libelle="Langue (locale)">
            <input className="osiris-input text-xs font-mono w-full" value={profil.locale ?? ''} onChange={e => maj({ locale: e.target.value })} />
          </Champ>
          <Champ libelle="Clavier">
            <input className="osiris-input text-xs font-mono w-full" value={profil.keyboard ?? ''} onChange={e => maj({ keyboard: e.target.value })} />
          </Champ>
          <Champ libelle="Fuseau horaire">
            <input className="osiris-input text-xs font-mono w-full" value={profil.timezone ?? ''} onChange={e => maj({ timezone: e.target.value })} />
          </Champ>
        </div>
      </Section>

      {os === 'windows' && (
        <Section titre="Windows">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <Champ libelle="Image (golden image)" aide="Vide = install.wim de l'ISO.">
              <span className="flex gap-1">
                <input className="osiris-input text-xs font-mono flex-1 min-w-0" value={profil.win_image ?? ''} onChange={e => maj({ win_image: e.target.value })} />
                <button type="button" onClick={onParcourirWim} className="osiris-btn-contour text-xs px-2 flex-shrink-0">Parcourir…</button>
              </span>
            </Champ>
            <Champ libelle="Édition dans l'image (index)" aide="1 = Famille, 6 = Professionnel.">
              <input type="number" min={1} max={20} className="osiris-input text-xs font-mono w-full" value={profil.win_index ?? 6} onChange={e => maj({ win_index: parseInt(e.target.value) || 1 })} />
            </Champ>
            <Champ libelle="Rotation du mot de passe admin local (LAPS)">
              <select className="osiris-input text-xs w-full" value={profil.laps_rotation_days ?? 0} onChange={e => maj({ laps_rotation_days: parseInt(e.target.value) })}>
                <option value={0}>Désactivée</option>
                <option value={30}>Tous les 30 jours</option>
                <option value={60}>Tous les 60 jours</option>
                <option value={90}>Tous les 90 jours</option>
                <option value={180}>Tous les 180 jours</option>
              </select>
            </Champ>
          </div>
          <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
            <input type="checkbox" checked={profil.enable_bitlocker ?? true} onChange={e => maj({ enable_bitlocker: e.target.checked })} className="accent-blue-500" />
            Activer BitLocker (clé de récupération gardée dans OSIRIS)
          </label>
          {profil.enable_bitlocker && (
            <label className="flex items-center gap-2 text-xs text-slate-400 cursor-pointer pl-5">
              <input type="checkbox" checked={profil.bitlocker_pin ?? false} onChange={e => maj({ bitlocker_pin: e.target.checked })} className="accent-amber-500" />
              PIN à 6 chiffres demandé à chaque démarrage (TPM + PIN)
            </label>
          )}
        </Section>
      )}

      {linux && (
        <Section titre={os === 'ubuntu' ? 'Ubuntu' : 'Debian'}>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <Champ libelle="Compte local">
              <input className="osiris-input text-xs font-mono w-full" value={profil.default_user ?? ''} onChange={e => maj({ default_user: e.target.value })} />
            </Champ>
            <Champ libelle="Paquets supplémentaires" aide="Séparés par des virgules : htop,vim">
              <input className="osiris-input text-xs font-mono w-full" value={profil.extra_packages ?? ''} onChange={e => maj({ extra_packages: e.target.value })} />
            </Champ>
            <Champ libelle="Clés SSH autorisées (une par ligne)" large
              aide="Le compte local est créé au premier démarrage s'il n'existe pas, et ces clés lui ouvrent le SSH. Sans clé, une VM clonée reste inaccessible.">
              <textarea rows={3} placeholder="ssh-ed25519 AAAA… utilisateur@poste" className="osiris-input text-[11px] font-mono w-full resize-y" value={profil.ssh_authorized_keys ?? ''} onChange={e => maj({ ssh_authorized_keys: e.target.value })} />
            </Champ>
            <Champ libelle="Serveurs de temps (NTP)" aide="Séparés par des virgules. Vide = ceux de l'image.">
              <input className="osiris-input text-xs font-mono w-full" value={profil.ntp_servers ?? ''} onChange={e => maj({ ntp_servers: e.target.value })} />
            </Champ>
            <Champ libelle="Miroir apt" aide="http://… — vide = celui de l'image.">
              <input className="osiris-input text-xs font-mono w-full" value={profil.apt_mirror ?? ''} onChange={e => maj({ apt_mirror: e.target.value })} />
            </Champ>
            <Champ libelle="Proxy apt" aide="http://…:3142 — vide = aucun.">
              <input className="osiris-input text-xs font-mono w-full" value={profil.apt_proxy ?? ''} onChange={e => maj({ apt_proxy: e.target.value })} />
            </Champ>
          </div>
          <p className="text-[11px] text-slate-500 leading-snug">Sur un réseau qui ne sort pas librement, les serveurs publics sont injoignables : viser les contrôleurs de domaine règle l'heure ET l'AD, qui refuse toute authentification au-delà de 5 min d'écart.</p>
          <div>
            <p className="text-xs font-medium text-slate-400 mb-1">Gabarit des VM créées avec ce profil <span className="text-slate-500 font-normal">(valeurs proposées à la création d'une VM)</span></p>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <Champ libelle="vCPU"><input type="number" min={1} max={64} className="osiris-input text-xs w-full" value={profil.vm_vcpus ?? 2} onChange={e => maj({ vm_vcpus: Number(e.target.value) })} /></Champ>
              <Champ libelle="RAM (Mo)"><input type="number" min={512} step={512} className="osiris-input text-xs w-full" value={profil.vm_ram_mb ?? 2048} onChange={e => maj({ vm_ram_mb: Number(e.target.value) })} /></Champ>
              <Champ libelle="Disque système (Go)"><input type="number" min={8} className="osiris-input text-xs w-full" value={profil.vm_disk_gb ?? 20} onChange={e => maj({ vm_disk_gb: Number(e.target.value) })} /></Champ>
              <Champ libelle="Disque /data (Go)" aide="0 = aucun"><input type="number" min={0} className="osiris-input text-xs w-full" value={profil.vm_data_disk_gb ?? 0} onChange={e => maj({ vm_data_disk_gb: Number(e.target.value) })} /></Champ>
            </div>
          </div>
          <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
            <input type="checkbox" checked={profil.set_root_password ?? false} onChange={e => maj({ set_root_password: e.target.checked })} className="accent-blue-500" />
            Mot de passe root de secours (généré, chiffré, visible dans la fiche de la machine)
          </label>
          {os === 'ubuntu' && profil.machine_type !== 'server' && (
            <div className="space-y-1">
              <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
                <input type="checkbox" checked={profil.enable_bitlocker ?? true} onChange={e => maj({ enable_bitlocker: e.target.checked })} className="accent-blue-500" />
                Chiffrer le disque (LUKS lié à la puce TPM, clé de récupération dans OSIRIS)
              </label>
              {profil.enable_bitlocker && (
                <label className="flex items-center gap-2 text-xs text-slate-400 cursor-pointer pl-5">
                  <input type="checkbox" checked={profil.bitlocker_pin ?? false} onChange={e => maj({ bitlocker_pin: e.target.checked })} className="accent-amber-500" />
                  PIN à 6 chiffres à chaque démarrage (visible dans la fiche du poste)
                </label>
              )}
              <p className="text-[11px] text-slate-500">PC physique uniquement : le choix se fait à l'installation, il faut redéployer pour le changer.</p>
            </div>
          )}
        </Section>
      )}

      <Section titre="Domaine Active Directory">
        <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
          <input type="checkbox" checked={profil.join_domain ?? true} onChange={e => maj({ join_domain: e.target.checked })} className="accent-blue-500" />
          Joindre le domaine
        </label>
        {profil.join_domain && (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <Champ libelle="Configuration AD" aide="Une fiche Domaine AD centralise le domaine et le compte de jonction d'un client.">
              <select className="osiris-input text-xs w-full" value={profil.domain_config_id ?? 0} onChange={e => maj({ domain_config_id: Number(e.target.value) })}>
                <option value={0}>Domaine saisi dans ce profil</option>
                {domainConfigs.map(dc => <option key={dc.id} value={dc.id}>{libelleFiche(dc, organizations)}</option>)}
              </select>
            </Champ>
            {fiche
              ? <FicheAdLiee fiche={fiche} className="sm:col-span-2" />
              : <Champ libelle="Domaine"><input className="osiris-input text-xs font-mono w-full" value={profil.domain ?? ''} onChange={e => maj({ domain: e.target.value })} /></Champ>}
            {compteSaisiDansLeProfil(fiche) && (<>
              <Champ libelle="Compte de jonction" aide="ex. svc-joinpc">
                <input className="osiris-input text-xs font-mono w-full" value={profil.domain_join_user ?? ''} onChange={e => maj({ domain_join_user: e.target.value })} />
              </Champ>
              <Champ libelle="Mot de passe de jonction" aide={edition ? 'Laisser vide pour le garder.' : undefined}>
                {/* Non contrôlé, comme avant : en modification, la valeur reçue reste
                    telle quelle tant qu'on ne tape rien. */}
                <input type="password" className="osiris-input text-xs font-mono w-full" onChange={e => maj({ domain_join_password: e.target.value })} />
              </Champ>
            </>)}
          </div>
        )}
      </Section>

      {os === 'windows' && (
        <Section titre="Lecteurs et imprimantes réseau">
          {drives.map((d, i) => (
            <div key={i} className="flex gap-1">
              <input maxLength={1} placeholder="Z" aria-label="Lettre du lecteur" value={d.letter} onChange={e => { const a = [...drives]; a[i] = { ...a[i], letter: e.target.value.toUpperCase() }; maj({ network_drives: JSON.stringify(a) }) }} className="osiris-input text-xs font-mono w-12 text-center" />
              <input placeholder="\\serveur\partage" aria-label="Chemin du partage" value={d.path} onChange={e => { const a = [...drives]; a[i] = { ...a[i], path: e.target.value }; maj({ network_drives: JSON.stringify(a) }) }} className="osiris-input text-xs font-mono flex-1" />
              <button type="button" aria-label="Retirer ce lecteur" onClick={() => maj({ network_drives: JSON.stringify(drives.filter((_, j) => j !== i)) })} className="osiris-action-btn osiris-action-btn--danger"><IcoX /></button>
            </div>
          ))}
          <button type="button" onClick={() => maj({ network_drives: JSON.stringify([...drives, { letter: '', path: '' }]) })} className="osiris-btn-contour text-xs">+ Ajouter un lecteur</button>
          {printers.map((pr, i) => (
            <div key={i} className="flex gap-1">
              <input placeholder="\\serveur\imprimante" aria-label="Chemin de l'imprimante" value={pr} onChange={e => { const a = [...printers]; a[i] = e.target.value; maj({ printers: JSON.stringify(a) }) }} className="osiris-input text-xs font-mono flex-1" />
              <button type="button" aria-label="Retirer cette imprimante" onClick={() => maj({ printers: JSON.stringify(printers.filter((_, j) => j !== i)) })} className="osiris-action-btn osiris-action-btn--danger"><IcoX /></button>
            </div>
          ))}
          <button type="button" onClick={() => maj({ printers: JSON.stringify([...printers, '']) })} className="osiris-btn-contour text-xs ml-2">+ Ajouter une imprimante</button>
        </Section>
      )}

      <Section titre={`Script après installation (${os === 'windows' ? 'PowerShell' : 'Bash'})`}>
        <textarea rows={3} aria-label="Script après installation" placeholder={os === 'windows' ? '# PowerShell' : '# Bash — ex. apt-get install -y …'} value={profil.post_script ?? ''} onChange={e => maj({ post_script: e.target.value })} className="osiris-input text-[11px] font-mono w-full resize-y" />
      </Section>

      {eligible.length > 0 && (
        <Section titre="Applications à installer">
          {os === 'windows' && (
            <GoldenImageWarning winImage={profil.win_image ?? ''} hasSelectedApps={selected.size > 0} onClearApps={() => maj({ app_ids: '' })} />
          )}
          <AppGrid apps={eligible} selected={selected} onToggle={toggle} />
          <PolitiqueWithSecure apps={eligible} selected={selected} value={profil.withsecure_profile_id ?? ''} onChange={v => maj({ withsecure_profile_id: v })} />
          <EtiquetteGlpi machineType={profil.machine_type} value={profil.glpi_tag ?? ''} onChange={v => maj({ glpi_tag: v })} />
        </Section>
      )}
    </div>
  )
}

export function ProfilesSection({ token, profiles, apps, domainConfigs, organizations, onProfilesChanged }: ProfilesSectionProps) {
  // Un seul formulaire, en modale (tour UX A1) : création ou modification.
  const [formulaire, setFormulaire] = useState<{ edition: boolean; profil: Partial<Profile> } | null>(null)
  const [confirmDelete, setConfirmDelete] = useState<Profile | null>(null)
  const [wims, setWims] = useState<WimFile[]>([])
  const [showWimPicker, setShowWimPicker] = useState(false)
  const maj = (patch: Partial<Profile>) => setFormulaire(f => f && { ...f, profil: { ...f.profil, ...patch } })

  const fetchWims = () => {
    fetch(`${API_URL}/wims`, { headers: authHeader(token) })
      .then(r => r.ok ? r.json() : [])
      .then(data => setWims(Array.isArray(data) ? data : []))
      .catch(() => {})
  }

  const enregistrer = (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    if (!formulaire) return
    const { edition, profil } = formulaire
    fetch(edition ? `${API_URL}/profiles/${profil.id}` : `${API_URL}/profiles`, {
      method: edition ? 'PATCH' : 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeader(token) },
      body: JSON.stringify(profil),
    })
      .then(res => lireReponse(res, edition ? 'Mise à jour refusée' : 'Création refusée'))
      .then(() => { setFormulaire(null); onProfilesChanged(); toast.success(edition ? 'Profil mis à jour' : 'Profil créé') })
      .catch((err: Error) => toast.error(err.message))
  }

  const handleDeleteProfile = (id: number) => {
    fetch(`${API_URL}/profiles/${id}`, { method: 'DELETE', headers: authHeader(token) })
      .then(r => lireReponse(r, 'Suppression refusée'))
      .then(() => { onProfilesChanged(); toast.success('Profil supprimé') })
      .catch((e: Error) => toast.error(e.message))
  }

  const handleCloneProfile = (id: number) => {
    fetch(`${API_URL}/profiles/${id}/clone`, { method: 'POST', headers: authHeader(token) })
      .then(r => lireReponse(r, 'Duplication refusée'))
      .then(() => { onProfilesChanged(); toast.success('Profil dupliqué') })
      .catch((e: Error) => toast.error(e.message))
  }

  // Tour UX A2 : les profils servis d'abord ; ceux qu'aucune machine n'utilise sont
  // repliés, et leurs alertes n'y crient plus en rouge (rien ne casse tant
  // qu'aucune machine ne s'en sert).
  // Compté par l'API sur toutes les machines (la liste de l'écran peut être filtrée).
  const nb = (p: Profile) => p.nb_machines ?? 0
  const utilises = profiles.filter(p => nb(p) > 0).sort((a, b) => nb(b) - nb(a))
  const inutilises = profiles.filter(p => nb(p) === 0)
  const carte = (p: Profile) => {
    const n = nb(p)
    const rouge = !!p.resume?.alerte && n > 0
    return (
      <div key={p.id} className={`flex items-start justify-between py-2 px-3 border rounded ${rouge ? 'border-red-800/70' : 'border-slate-800/60'}`}>
        <div className="min-w-0">
          <span className="text-white text-sm font-medium">{p.name}</span>
          <span className={`ml-2 osiris-os-badge osiris-os-badge--${p.os}`}>{p.os}</span>
          {p.machine_type === 'server' && <span className="ml-1 text-[11px] text-amber-500">serveur</span>}
          <p className="text-xs text-slate-400 mt-0.5">
            {n ? `Utilisé par ${n} machine${n > 1 ? 's' : ''}` : 'Utilisé par aucune machine'}
            <span className="text-slate-600"> · {p.locale} · {p.keyboard} · {p.timezone}</span>
          </p>
          <ResumeProfil resume={p.resume} />
        </div>
        <div className="flex gap-1 ml-3 flex-shrink-0">
          <button onClick={() => setFormulaire({ edition: true, profil: { ...p } })} className="osiris-action-btn" title="Modifier" aria-label={`Modifier ${p.name}`}><IcoPencil /></button>
          <button onClick={() => handleCloneProfile(p.id)} className="osiris-action-btn" title="Dupliquer" aria-label={`Dupliquer ${p.name}`}><IcoCopy /></button>
          <button onClick={() => setConfirmDelete(p)} className="osiris-action-btn osiris-action-btn--danger" title="Supprimer" aria-label={`Supprimer ${p.name}`}><IcoX /></button>
        </div>
      </div>
    )
  }

  return (
    <>
      <div className="osiris-table-wrap p-5 space-y-4 md:col-span-2">
        <div className="flex items-center justify-between gap-3">
          <h2 className="text-sm font-semibold text-slate-200">Profils de déploiement</h2>
          <button onClick={() => setFormulaire({ edition: false, profil: { ...EMPTY_PROFILE } })} className="osiris-btn text-xs">+ Nouveau profil</button>
        </div>
        {utilises.length > 0 && <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">{utilises.map(carte)}</div>}
        {inutilises.length > 0 && (
          <details className="osiris-details" open={utilises.length === 0}>
            <summary>{inutilises.length} profil{inutilises.length > 1 ? 's' : ''} utilisé{inutilises.length > 1 ? 's' : ''} par aucune machine</summary>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 mt-2">{inutilises.map(carte)}</div>
          </details>
        )}
      </div>

      {/* ── Modale : navigateur WIM (au-dessus du formulaire) ── */}
      {showWimPicker && (
        <div className="osiris-overlay" style={{ zIndex: 60 }} {...fermerSiClicDehors(() => setShowWimPicker(false))}>
          <div className="osiris-modal w-full max-w-md">
            <div className="osiris-modal-header">
              <span className="text-sm font-semibold">Fichiers WIM disponibles</span>
              <button onClick={() => setShowWimPicker(false)} className="osiris-action-btn" aria-label="Fermer"><IcoX /></button>
            </div>
            <div className="p-4 space-y-1 max-h-80 overflow-y-auto">
              {wims.length === 0 && <p className="text-xs text-slate-600">Aucun fichier WIM trouvé dans /srv/data/windows/</p>}
              {wims.map(w => (
                <button key={w.name} type="button"
                  onClick={() => { maj({ win_image: w.is_golden ? w.name : '' }); setShowWimPicker(false) }}
                  className="w-full flex items-center justify-between px-3 py-2 rounded text-xs hover:bg-slate-800 transition-colors text-left">
                  <span className="flex items-center gap-2">
                    <span className="font-mono text-white">{w.name}</span>
                    <span className="text-[11px] text-slate-500">{w.is_golden ? 'golden image' : 'image Windows de base'}</span>
                  </span>
                  <span className="text-slate-500 shrink-0">{w.size_mb.toLocaleString('fr-FR')} Mo</span>
                </button>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* ── Modale : le formulaire de profil (création ou modification) ── */}
      {formulaire && (
        <div className="osiris-overlay">
          <form onSubmit={enregistrer} className="osiris-modal" style={{ maxWidth: '46rem', width: '100%' }}>
            <div className="osiris-modal-header">
              <span className="font-semibold text-white">{formulaire.edition ? `Modifier le profil « ${formulaire.profil.name} »` : 'Nouveau profil'}</span>
              <button type="button" onClick={() => setFormulaire(null)} aria-label="Fermer" className="text-slate-600 hover:text-slate-300 cursor-pointer transition-colors p-1"><IcoX cls="w-4 h-4" /></button>
            </div>
            <div className="p-5">
              <FormulaireProfil profil={formulaire.profil} maj={maj} edition={formulaire.edition}
                apps={apps} domainConfigs={domainConfigs} organizations={organizations}
                onParcourirWim={() => { fetchWims(); setShowWimPicker(true) }} />
              <div className="flex gap-2 justify-end pt-5">
                <button type="button" onClick={() => setFormulaire(null)} className="osiris-btn-ghost text-xs">Annuler</button>
                <button type="submit" className="osiris-btn text-xs">{formulaire.edition ? 'Enregistrer' : 'Créer le profil'}</button>
              </div>
            </div>
          </form>
        </div>
      )}

      {/* ── Modale : confirmation suppression profil ── */}
      {confirmDelete && (
        <div className="osiris-overlay" style={{ zIndex: 60 }} {...fermerSiClicDehors(() => setConfirmDelete(null))}>
          <div className="osiris-modal osiris-modal--danger">
            <div className="osiris-modal-header" style={{ borderBottomColor: 'rgba(185,28,28,0.25)' }}>
              <h2 className="text-sm font-semibold text-red-400">Supprimer ce profil ?</h2>
            </div>
            <div className="p-6 space-y-5">
              <p className="text-sm text-slate-400">
                Le profil <span className="font-mono text-white">{confirmDelete.name}</span> sera définitivement supprimé.
                {nb(confirmDelete) > 0 && <> Il est utilisé par <b className="text-white">{nb(confirmDelete)} machine{nb(confirmDelete) > 1 ? 's' : ''}</b>.</>}
              </p>
              <div className="flex gap-3 justify-end">
                <button onClick={() => setConfirmDelete(null)} className="osiris-btn-ghost">Annuler</button>
                <button onClick={() => { handleDeleteProfile(confirmDelete.id); setConfirmDelete(null) }} className="osiris-btn osiris-btn--danger">Supprimer</button>
              </div>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
