// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { libelleStatut } from './statuts'
import { MotDePasseLisible } from './MotDePasseLisible'
import React, { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import type { Machine, DeploymentEvent, SnapshotEntry } from './types'
import { authHeader } from './types'
import { lireReponse } from './api'
import { commandeSsh, ecartAvecLaFiche, provenanceAdresse, type AdresseMachine } from './adresseMachine'
import { AdressageVm } from './AdressageVm'
import { IcoX, IcoTerminal, IcoCamera, IcoDownload } from './icons'
import { premierDemarrageInacheve } from './filtresMachines'
import { etatLigne } from './etatLigne'
import { fermerSiClicDehors } from './clicDehors'
import { RemplacerMateriel } from './RemplacerMateriel'
import { ForcerStatut } from './ForcerStatut'

const API_URL = import.meta.env.VITE_API_URL ?? ''

interface VmProps {
  consoleUrl: string
  powerState: { status: string; cpu: number; mem_mb: number } | null
  powerLoading: boolean
  onRefreshStatus: () => void
  onPower: (action: string) => void
  snapshots: SnapshotEntry[]
  snapshotsLoading: boolean
  snapshotCreating: boolean
  newSnapName: string
  newSnapDesc: string
  onNewSnapNameChange: (v: string) => void
  onNewSnapDescChange: (v: string) => void
  onCreateSnapshot: () => void
  onDeleteSnapshot: (name: string) => void
  onRollback: (name: string) => void
}

interface MachineDetailPanelProps {
  machine: Machine
  token: string
  isAdmin: boolean
  profileName: string | null
  deployLog: string[]
  onDownloadLog: () => void
  history: DeploymentEvent[]
  bitlocker?: { key: string | null; pin: string | null }
  onFetchBitlockerKey: () => void
  lapsPassword?: { password: string; perime: boolean }
  onFetchLapsPassword: () => void
  onSaveUserName: (name: string) => void
  onSaveUserEmail: (email: string) => void
  onSaveNotes: (notes: string) => void
  onClose: () => void
  /** La fiche suit désormais une autre MAC (matériel remplacé). */
  onMaterielRemplace: (nouvelleMac: string) => void
  /** Statut déclaré à la main : relire journal et historique. */
  onStatutForce: () => void
  /** Adressage déclaré corrigé : relire la liste. */
  onAdressageModifie: () => void
  vm?: VmProps
  /** Organisation (ou client libre) de la machine, pour la fiche d'information. */
  clientName: string | null
  /** Actions dans la fiche (tour UX F1) : plus besoin de la fermer pour agir. */
  onModifier: () => void
  onCopier?: () => void
  onRedeployer?: () => void
  redeploiementEnCours?: boolean
}

interface Controle { name: string; ok: boolean; detail: string }

/** Une ligne de la fiche d'information. Hors du composant : redéfinie à chaque
 *  rendu, elle remonterait ses champs (et leur saisie) à chaque mise à jour reçue. */
function Info({ libelle, children }: { libelle: string; children: React.ReactNode }) {
  return (
    <>
      <dt className="text-xs text-slate-500">{libelle}</dt>
      <dd className="text-xs text-slate-200 min-w-0 break-words">{children}</dd>
    </>
  )
}

const copy = (text: string, label: string) => {
  navigator.clipboard.writeText(text)
  toast.success(`${label} copié`)
}

export function MachineDetailPanel({
  machine, token, isAdmin, profileName, deployLog, onDownloadLog, history, bitlocker, onFetchBitlockerKey,
  lapsPassword, onFetchLapsPassword, onSaveUserName, onSaveUserEmail, onSaveNotes, onClose, onMaterielRemplace, onStatutForce, onAdressageModifie, vm,
  clientName, onModifier, onCopier, onRedeployer, redeploiementEnCours,
}: MachineDetailPanelProps) {
  const logRef = useRef<HTMLPreElement | null>(null)
  // Heure d'ouverture de la fiche : le rendu doit rester pur (pas de Date.now() dedans).
  const [ouvertA] = useState(() => Date.now())

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight
  }, [deployLog])

  // Lue à l'ouverture et quand la machine change de statut : une VM qui vient de
  // finir son déploiement a peut-être enfin une adresse à montrer.
  const [adresse, setAdresse] = useState<AdresseMachine | null>(null)
  const [compteRetire, setCompteRetire] = useState(false)
  const retirerCompte = (nom: string) => {
    if (!confirm(`Retirer « ${nom} » de la fiche ?\n\nLe compte n'est PAS supprimé de la VM : la fiche cesse seulement de le recréer à chaque redéploiement.`)) return
    fetch(`${API_URL}/machines/${machine.mac}/compte`, { method: 'DELETE', headers: authHeader(token) })
      .then(r => lireReponse(r, 'Retrait refusé'))
      .then(() => { setCompteRetire(true); toast.success(`« ${nom} » retiré de la fiche`) })
      .catch((e: Error) => toast.error(e.message))
  }
  // Les contrôles en détail : la liste n'en transporte que les noms en échec.
  const [controles, setControles] = useState<Controle[] | null>(null)
  useEffect(() => {
    let annule = false
    fetch(`${API_URL}/machines/${machine.mac}/controles`, { headers: authHeader(token) })
      .then(r => r.ok ? r.json() : null)
      .then((c: { tests: Controle[] } | null) => { if (!annule) setControles(c?.tests ?? []) })
      .catch(() => { if (!annule) setControles([]) })
    return () => { annule = true }
  }, [machine.mac, machine.smoke_status, token])
  const etat = etatLigne(machine, ouvertA)
  const fmtDate = (iso: string) => new Date(iso).toLocaleString('fr-FR', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' })
  const enEchec = (controles ?? []).filter(t => !t.ok)
  const reussis = (controles ?? []).filter(t => t.ok)

  useEffect(() => {
    let annule = false
    fetch(`${API_URL}/machines/${machine.mac}/adresse`, { headers: authHeader(token) })
      .then(r => r.ok ? r.json() : null)
      .then((a: AdresseMachine | null) => { if (!annule) setAdresse(a) })
      .catch(() => {})
    return () => { annule = true }
  }, [machine.mac, machine.status, machine.ip_cidr, token])

  const fmtMac = (m: string) => m.match(/.{1,2}/g)?.join(':').toUpperCase()

  return (
    <div className="osiris-sheet-overlay" {...fermerSiClicDehors(onClose)}>
      <div className="osiris-sheet">
        {/* ── En-tête : qui, dans quel état, et quoi faire (tour UX F1) ── */}
        <div className="osiris-modal-header flex-shrink-0 items-start">
          <div className="min-w-0 space-y-1.5">
            <h2 className="text-lg font-bold text-white font-mono truncate">{machine.hostname}</h2>
            <p className="text-xs text-slate-400">{[clientName, profileName].filter(Boolean).join(' · ') || 'Sans organisation ni profil'}</p>
            <p className="flex items-center gap-2 flex-wrap">
              <span className={`osiris-pastille osiris-pastille--${etat.ton}`}>{etat.libelle}</span>
              {etat.detail && <span className={`text-xs ${etat.ton === 'attention' ? 'text-amber-400' : 'text-slate-400'}`}>{etat.detail}</span>}
              {etat.acquitte && <span className="text-xs text-emerald-600">vu ✓</span>}
            </p>
            <div className="flex items-center gap-2 flex-wrap pt-1">
              <button onClick={onModifier} className="osiris-btn-contour text-xs">Modifier</button>
              {onCopier && <button onClick={onCopier} className="osiris-btn-contour text-xs">Copier la fiche</button>}
              {onRedeployer && (
                <button onClick={onRedeployer} disabled={redeploiementEnCours} className="osiris-btn-contour osiris-btn-contour--danger text-xs">
                  {redeploiementEnCours ? 'Redéploiement…' : 'Redéployer…'}
                </button>
              )}
            </div>
          </div>
          <button onClick={onClose} aria-label="Fermer la fiche" className="text-slate-600 hover:text-slate-300 cursor-pointer transition-colors p-1 flex-shrink-0"><IcoX cls="w-4 h-4" /></button>
        </div>

        <div className="osiris-sheet-body p-5 space-y-5">
          {/* ── Échec : la cause, écrite par OSIRIS, en tête de fiche ── */}
          {machine.status === 'failed' && (
            <div className="rounded border border-red-500/40 bg-red-500/10 p-3 space-y-1.5">
              <p className="text-[11px] font-bold text-red-400">Déploiement en échec</p>
              {machine.derniere_ligne ? (
                <p className="text-[10px] text-slate-300 whitespace-pre-wrap">{machine.derniere_ligne}</p>
              ) : (
                <p className="text-[10px] text-slate-300">Aucune explication enregistrée : voir le journal ci-dessous.</p>
              )}
              <p className="text-[10px] text-slate-400">
                Le journal complet du déploiement est plus bas sur cette fiche.
              </p>
            </div>
          )}

          {/* ── Premier démarrage inachevé : la fiche « déployée » ne suffit pas ── */}
          {premierDemarrageInacheve(machine, ouvertA) && (
            <div className="rounded border border-amber-500/40 bg-amber-500/10 p-3 space-y-1.5">
              <p className="text-[11px] font-bold text-amber-400">Premier démarrage inachevé</p>
              <p className="text-[10px] text-slate-300">
                Windows est installé, mais la préparation qui suit (domaine, applications, BitLocker,
                nettoyage) ne s'est pas terminée : le PC n'a jamais envoyé ses tests de fin.
              </p>
              {machine.derniere_ligne && (
                <p className="text-[10px] font-mono text-slate-400">Arrêté à : {machine.derniere_ligne}</p>
              )}
              <p className="text-[10px] text-slate-300 font-semibold">À faire :</p>
              <ol className="text-[10px] text-slate-300 list-decimal ml-4 space-y-0.5">
                {machine.has_bitlocker && (
                  <li>Regarder l'écran du PC. S'il demande un <b>PIN BitLocker</b>, il est plus bas sur cette
                    fiche ; une fois saisi, la préparation reprend toute seule (PC déployés depuis le 13/11/2026).</li>
                )}
                <li>Si rien ne bouge : allumer le PC sur le réseau et attendre quelques minutes, puis lire le
                  journal ci-dessous. Sinon, finir à la main d'après le journal, ou redéployer.</li>
                <li>Sur le PC, vérifier que <span className="font-mono">C:\osiris-firstboot.ps1</span> a disparu
                  (il contient des mots de passe) ainsi que le compte <span className="font-mono">osiris-admin</span>.
                  Sinon, les supprimer.</li>
              </ol>
            </div>
          )}

          {/* ── Contrôles de fin d'installation, en détail (tour UX F2) ── */}
          {machine.smoke_status && (
            <section>
              <h3 className="text-xs font-semibold text-slate-400 mb-1.5">
                Contrôles de fin d'installation
                <span className={`ml-2 ${enEchec.length ? 'text-amber-400' : 'text-emerald-500'}`}>
                  {controles === null ? '' : enEchec.length ? `${enEchec.length} en échec sur ${controles.length}` : `tous réussis (${controles.length})`}
                </span>
              </h3>
              {controles === null ? (
                <p className="text-xs text-slate-600">Lecture…</p>
              ) : (
                <>
                  {enEchec.length > 0 && (
                    <ul className="space-y-1.5 mb-2">
                      {enEchec.map(t => (
                        <li key={t.name} className="rounded border border-amber-500/30 bg-amber-500/5 px-3 py-2">
                          <p className="text-xs font-semibold text-amber-300">{t.name}</p>
                          {t.detail && <p className="text-xs text-slate-300 mt-0.5">{t.detail}</p>}
                        </li>
                      ))}
                    </ul>
                  )}
                  {reussis.length > 0 && (
                    <details className="osiris-details">
                      <summary>{reussis.length} contrôle{reussis.length > 1 ? 's' : ''} réussi{reussis.length > 1 ? 's' : ''}</summary>
                      <ul className="mt-1.5 space-y-0.5">
                        {reussis.map(t => (
                          <li key={t.name} className="text-xs text-slate-400 flex gap-2">
                            <span className="text-emerald-500">✓</span><span>{t.name}</span>
                            {t.detail && <span className="text-slate-600">{t.detail}</span>}
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}
                </>
              )}
            </section>
          )}

          {/* ── Fiche d'information : tout ce qu'on sait de la machine, OU comprise
               (tour UX M6 : « une fiche d'information avec toutes les infos »). ── */}
          <section>
            <h3 className="text-xs font-semibold text-slate-400 mb-2">Informations</h3>
            <dl className="grid grid-cols-[8.5rem_minmax(0,1fr)] gap-x-3 gap-y-1.5">
              <Info libelle="Adresse IP">
            {adresse === null ? (
                  <p className="text-[10px] font-mono text-slate-700">Lecture…</p>
                ) : (() => {
                  const prov = provenanceAdresse(adresse)
                  const ssh = commandeSsh(adresse)
                  return (
                    <div className="space-y-1">
                      <div className="flex items-center gap-2 flex-wrap">
                        {adresse.ip && (
                          <button onClick={() => copy(adresse.ip, 'Adresse')} title="Copier l'adresse"
                            className="text-sm font-mono text-white hover:text-blue-300 cursor-pointer">
                            {adresse.ip}
                          </button>
                        )}
                        <span className={`text-[10px] font-mono ${prov.sure ? 'text-green-400' : 'text-amber-500'}`}>
                          {prov.sure ? '●' : '○'} {prov.texte}
                        </span>
                      </div>
                      {adresse.ips.length > 1 && (
                        <p className="text-[10px] font-mono text-slate-500">Autres adresses de la carte : {adresse.ips.filter(i => i !== adresse.ip).join(', ')}</p>
                      )}
                      {ssh && (
                        <button onClick={() => copy(ssh, 'Commande SSH')}
                          className="osiris-btn text-[10px] px-2 py-0.5 font-mono flex items-center gap-1"
                          title="Copier la commande de connexion">
                          <IcoTerminal cls="w-3 h-3" /> {ssh}
                        </button>
                      )}
                      {machine.hypervisor_id != null && (
                        <AdressageVm machine={machine} token={token} ecart={ecartAvecLaFiche(adresse)}
                          onModifie={onAdressageModifie} />
                      )}
                    </div>
                  )
                })()}
              </Info>
              <Info libelle="Adresse MAC"><span className="font-mono">{fmtMac(machine.mac)}</span></Info>
              {machine.deploy_mac && (
                <Info libelle="Adaptateur USB">
                  <span className="font-mono text-amber-500" title="Libéré automatiquement une fois la machine déployée">{fmtMac(machine.deploy_mac)}</span>
                </Info>
              )}
              <Info libelle="Client">{clientName || '—'}</Info>
              <Info libelle="Profil">{profileName || '—'}</Info>
              <Info libelle="Système">{machine.os === 'windows' ? 'Windows' : machine.os === 'ubuntu' ? 'Ubuntu' : machine.os === 'debian' ? 'Debian' : machine.os}{vm ? ' (machine virtuelle)' : ''}</Info>
              <Info libelle="OU Active Directory">{machine.ou ? <span className="font-mono">{machine.ou}</span> : '—'}</Info>
              {machine.deployed_at && <Info libelle="Déployée le">{fmtDate(machine.deployed_at)}</Info>}
              {machine.hw_model && <Info libelle="Modèle">{machine.hw_model}</Info>}
              {machine.hw_serial && <Info libelle="N° de série"><span className="font-mono">{machine.hw_serial}</span></Info>}
              {machine.hw_cpu && <Info libelle="Processeur">{machine.hw_cpu}</Info>}
              {(machine.hw_ram_gb || machine.hw_disk_gb) ? (
                <Info libelle="Mémoire, disque">
                  {[machine.hw_ram_gb ? `${machine.hw_ram_gb} Go de RAM` : '', machine.hw_disk_gb ? `${machine.hw_disk_gb} Go ${machine.hw_disk_type || ''}`.trim() : ''].filter(Boolean).join(' · ')}
                </Info>
              ) : null}
              <Info libelle="Utilisateur">
                <span className="flex gap-2">
                  <input placeholder="Nom" aria-label="Nom de l'utilisateur" defaultValue={machine.user_name ?? ''}
                    onBlur={e => { if (e.target.value !== (machine.user_name ?? '')) onSaveUserName(e.target.value) }}
                    className="osiris-input text-xs flex-1" />
                  <input placeholder="E-mail" aria-label="E-mail de l'utilisateur" defaultValue={machine.user_email ?? ''}
                    onBlur={e => { if (e.target.value !== (machine.user_email ?? '')) onSaveUserEmail(e.target.value) }}
                    className="osiris-input text-xs flex-1" />
                </span>
              </Info>
            </dl>
          </section>

          {/* ── Mot de passe admin local : LAPS sous Windows, root sous Linux ── */}
          {isAdmin && (
            <div>
              <p className="text-xs font-semibold text-slate-400 mb-1.5">
                {machine.os === 'windows'
                  ? 'Mot de passe admin local (LAPS)'
                  : machine.compte_mdp && machine.compte_mdp !== 'root'
                    ? (vm
                        ? `Mot de passe de ${machine.compte_mdp} (SSH et console)`
                        : `Mot de passe de ${machine.compte_mdp} (administrateur local, sudo)`)
                    : 'Mot de passe root (secours console)'}
              </p>
              {machine.has_laps ? (
                <div className="space-y-1.5">
                  {lapsPassword ? (
                    <>
                      <div className="flex items-center gap-2">
                        <MotDePasseLisible valeur={lapsPassword.password} />
                        <button onClick={() => copy(lapsPassword.password, 'Mot de passe')} className="osiris-btn text-[10px] px-2 py-0.5">Copier</button>
                      </div>
                      {lapsPassword.perime && (
                        <p className="text-[10px] text-amber-400 leading-snug">
                          Mot de passe de l'installation précédente : le redéploiement ne l'a pas encore remplacé.
                          Il ne fonctionne plus une fois l'installation commencée. Le nouveau arrive environ
                          1 minute après le premier démarrage.{' '}
                          <button onClick={onFetchLapsPassword} className="osiris-btn text-[10px] px-2 py-0.5">Recharger</button>
                        </p>
                      )}
                    </>
                  ) : (
                    <button onClick={onFetchLapsPassword} className="osiris-btn text-[10px] px-2 py-1">Afficher le mot de passe</button>
                  )}
                  {machine.laps_rotated_at && (
                    <p className="text-[10px] font-mono text-slate-600">
                      Dernière rotation : {new Date(machine.laps_rotated_at).toLocaleDateString('fr-FR', { day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit' })}
                    </p>
                  )}
                </div>
              ) : (
                <span className="text-[10px] font-mono text-slate-700">
                  {machine.os === 'windows'
                    ? 'Aucun mot de passe LAPS enregistré'
                    : 'Aucun mot de passe root enregistré'}
                </span>
              )}
            </div>
          )}

          {/* ── Chiffrement du disque (admins uniquement) : BitLocker, ou LUKS + TPM
               sur un poste Ubuntu (mêmes champs, même route). ── */}
          {isAdmin && (machine.os === 'windows' || machine.os === 'ubuntu') && (
            <div>
              <p className="text-xs font-semibold text-slate-400 mb-1.5">
                {machine.os === 'windows' ? 'BitLocker' : 'Chiffrement du disque (LUKS + TPM)'}
              </p>
              {machine.has_bitlocker ? (
                bitlocker ? (
                  <div className="space-y-1.5">
                    {bitlocker.pin && (
                      <div className="flex items-center gap-2">
                        <span className="text-[9px] text-slate-600 w-24 shrink-0">PIN (6 chiffres)</span>
                        <span className="font-mono text-[12px] text-amber-400 tracking-[0.2em]">{bitlocker.pin}</span>
                        <button onClick={() => copy(bitlocker.pin!, 'PIN')} className="osiris-btn text-[10px] px-2 py-0.5">Copier</button>
                      </div>
                    )}
                    {bitlocker.key && (
                      <div className="flex items-center gap-2">
                        <span className="text-[9px] text-slate-600 w-24 shrink-0">{machine.os === 'windows' ? 'Clé 48 chiffres' : 'Clé de récupération'}</span>
                        <span className="font-mono text-[10px] text-slate-300 tracking-wider break-all">{bitlocker.key}</span>
                        <button onClick={() => copy(bitlocker.key!, 'Clé')} className="osiris-btn text-[10px] px-2 py-0.5">Copier</button>
                      </div>
                    )}
                  </div>
                ) : (
                  <button onClick={onFetchBitlockerKey} className="osiris-btn text-[10px] px-2 py-1">Afficher les clés</button>
                )
              ) : (
                <span className="text-[10px] font-mono text-slate-700">Aucune clé enregistrée</span>
              )}
            </div>
          )}

          {/* ── Compte de la personne de cette VM : recréé à chaque redéploiement ── */}
          {isAdmin && machine.compte_vm && !compteRetire && (
            <div>
              <p className="text-xs font-semibold text-slate-400 mb-1.5">Compte de la VM</p>
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-xs font-mono text-white">{machine.compte_vm.nom}</span>
                <span className="text-[10px] font-mono text-slate-500">{machine.compte_vm.sudo ? 'avec sudo' : 'sans sudo'} · recréé à chaque redéploiement</span>
                <button onClick={() => retirerCompte(machine.compte_vm!.nom)}
                  className="osiris-btn text-[10px] px-2 py-0.5"
                  title="Le compte reste sur la VM : la fiche cesse seulement de le recréer. À faire quand il a été supprimé ou remplacé à la main.">
                  Retirer de la fiche
                </button>
              </div>
            </div>
          )}

          {/* ── Machine virtuelle (Proxmox) ── */}
          {vm && (
            <div>
              <p className="text-xs font-semibold text-slate-400 mb-1.5">Machine virtuelle</p>
              <div className="flex items-center gap-2 flex-wrap">
                <button onClick={vm.onRefreshStatus} className="osiris-action-btn" title={vm.powerState ? `VM ${vm.powerState.status} · CPU ${vm.powerState.cpu}% · RAM ${vm.powerState.mem_mb} Mo` : 'Voir statut VM'}>
                  <span className={`inline-block w-2 h-2 rounded-full ${!vm.powerState ? 'bg-slate-600' : vm.powerState.status === 'running' ? 'bg-green-500' : 'bg-red-500'}`} />
                </button>
                <span className="text-[10px] font-mono text-slate-500">
                  {vm.powerState ? `${vm.powerState.status} · CPU ${vm.powerState.cpu}% · RAM ${vm.powerState.mem_mb} Mo` : 'Statut inconnu'}
                </span>
                {vm.powerState?.status === 'running' ? (<>
                  <button onClick={() => vm.onPower('shutdown')} disabled={vm.powerLoading} title="Arrêt propre" className="osiris-action-btn text-[10px]">⏻</button>
                  <button onClick={() => vm.onPower('reboot')} disabled={vm.powerLoading} title="Redémarrer" className="osiris-action-btn text-[10px]">↺</button>
                </>) : vm.powerState?.status === 'stopped' ? (
                  <button onClick={() => vm.onPower('start')} disabled={vm.powerLoading} title="Démarrer la VM" className="osiris-action-btn text-[10px]">▶</button>
                ) : null}
                {vm.consoleUrl && (
                  <a href={vm.consoleUrl} target="_blank" rel="noreferrer" className="osiris-action-btn" title="Console noVNC (ouvre Proxmox)">
                    <IcoTerminal />
                  </a>
                )}
              </div>

              {/* Snapshots */}
              <div className="mt-3 pt-3 border-t border-slate-800/40 space-y-2">
                <p className="text-xs font-semibold text-slate-400 flex items-center gap-1.5"><IcoCamera cls="w-3 h-3" /> Snapshots</p>
                {vm.snapshotsLoading ? (
                  <p className="text-[10px] font-mono text-slate-600">Chargement…</p>
                ) : vm.snapshots.filter(s => s.name !== 'current').length === 0 ? (
                  <p className="text-[10px] font-mono text-slate-700">Aucun snapshot</p>
                ) : (
                  <div className="space-y-1">
                    {vm.snapshots.filter(s => s.name !== 'current').map(snap => (
                      <div key={snap.name} className="flex items-center gap-2 text-[10px] font-mono py-1 border-b border-slate-800/40 last:border-0 flex-wrap">
                        <span className="text-slate-400 font-semibold truncate" title={snap.name}>{snap.name}</span>
                        <span className="text-slate-600 flex-1 truncate">{snap.description || '—'}</span>
                        <button onClick={() => vm.onRollback(snap.name)} className="osiris-btn text-[9px] px-2 py-0.5 shrink-0">Restaurer</button>
                        <button onClick={() => vm.onDeleteSnapshot(snap.name)} className="osiris-action-btn osiris-action-btn--danger shrink-0"><IcoX cls="w-3 h-3" /></button>
                      </div>
                    ))}
                  </div>
                )}
                <div className="flex items-center gap-2 pt-1 flex-wrap">
                  <input value={vm.newSnapName} onChange={e => vm.onNewSnapNameChange(e.target.value)} placeholder="Nom du snapshot" className="osiris-input text-[10px] w-36 shrink-0" maxLength={40} />
                  <input value={vm.newSnapDesc} onChange={e => vm.onNewSnapDescChange(e.target.value)} placeholder="Description (optionnel)" className="osiris-input text-[10px] flex-1" />
                  <button onClick={vm.onCreateSnapshot} disabled={vm.snapshotCreating || !vm.newSnapName.trim()} className="osiris-btn text-[10px] px-3 shrink-0">
                    {vm.snapshotCreating ? '…' : 'Créer'}
                  </button>
                </div>
              </div>
            </div>
          )}

          {/* ── Notes ── */}
          <section>
            <h3 className="text-xs font-semibold text-slate-400 mb-1.5">Notes</h3>
            <NotesField initial={machine.notes ?? ''} onSave={onSaveNotes} />
          </section>

          {/* ── Journal et historique : en bas, repliables ; ouverts d'office
               pendant un déploiement ou après un échec, où c'est eux qu'on lit. ── */}
          <details className="osiris-details" open={machine.status === 'deploying' || machine.status === 'failed'}>
            <summary className="flex items-center gap-2">
              <span className="flex-1 text-left">{machine.status === 'deploying' ? 'Journal en direct' : 'Journal de déploiement'}</span>
              {/* Toujours proposé : le .txt sert l'historique complet, toutes tentatives. */}
              <button onClick={e => { e.preventDefault(); onDownloadLog() }}
                className="osiris-btn-contour text-[11px] px-2 py-0.5 flex items-center gap-1"
                title="Télécharger le journal complet (toutes les tentatives) au format .txt">
                <IcoDownload cls="w-3 h-3" /> .txt
              </button>
            </summary>
            <div className="mt-2">
            {deployLog.length > 0 ? (
                <pre ref={logRef} className="osiris-terminal text-[11px] font-mono leading-relaxed whitespace-pre-wrap">
                  {deployLog.join('\n')}
                  {machine.status === 'deploying' && <span className="osiris-terminal-cursor" />}
                </pre>
              ) : (
                <p className="text-[10px] font-mono text-slate-700">Aucune ligne pour le déploiement en cours</p>
              )}
            </div>
          </details>

          <details className="osiris-details">
            <summary>Historique des déploiements{history.length ? ` (${history.length})` : ''}</summary>
            <div className="mt-2">
            {history.length === 0 ? (
                <p className="text-[10px] font-mono text-slate-700">Aucun événement enregistré</p>
              ) : (
                <div className="space-y-px">
                  {history.map(ev => {
                    const colors: Record<string, string> = {
                      deployed: 'text-green-400', deploying: 'text-blue-400',
                      pending: 'text-slate-400', failed: 'text-red-400',
                    }
                    const d = new Date(ev.timestamp)
                    const fmt = d.toLocaleString('fr-FR', { day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit' })
                    return (
                      <div key={ev.id} className="flex items-center gap-3 text-[10px] font-mono py-0.5">
                        <span className="text-slate-600 shrink-0">{fmt}</span>
                        <span className={`font-bold w-20 shrink-0 ${colors[ev.status] ?? 'text-slate-400'}`}>{libelleStatut(ev.status)}</span>
                        <span className="text-slate-500 shrink-0">{ev.os || '-'}</span>
                        <span className="text-slate-600 truncate">{ev.profile_name || '-'}</span>
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
          </details>

          {/* ── Maintenance : rare, en dernier ── */}
          <details className="osiris-details">
            <summary>Maintenance de la fiche</summary>
            <div className="mt-3 space-y-4">
              <ForcerStatut machine={machine} token={token} onForce={onStatutForce} />
              {isAdmin && machine.hypervisor_id == null && (
                <RemplacerMateriel machine={machine} token={token} onRemplace={onMaterielRemplace} />
              )}
            </div>
          </details>
        </div>
      </div>
    </div>
  )
}

function NotesField({ initial, onSave }: { initial: string; onSave: (notes: string) => void }) {
  const valueRef = useRef(initial)
  return (
    <div className="flex gap-2">
      <textarea
        rows={2}
        placeholder="Notes libres sur cette machine..."
        defaultValue={initial}
        onChange={e => { valueRef.current = e.target.value }}
        className="osiris-input text-[10px] font-mono flex-1 resize-none"
      />
      <button onClick={() => onSave(valueRef.current)} className="osiris-btn text-[10px] px-3 self-start">Sauvegarder</button>
    </div>
  )
}
