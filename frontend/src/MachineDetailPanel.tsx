// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { libelleStatut } from './statuts'
import { MotDePasseLisible } from './MotDePasseLisible'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import type { Machine, DeploymentEvent, SnapshotEntry } from './types'
import { authHeader } from './types'
import { lireReponse } from './api'
import { commandeSsh, ecartAvecLaFiche, provenanceAdresse, type AdresseMachine } from './adresseMachine'
import { AdressageVm } from './AdressageVm'
import { IcoX, IcoTerminal, IcoCamera, IcoDownload } from './icons'
import { premierDemarrageInacheve } from './filtresMachines'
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
}

const copy = (text: string, label: string) => {
  navigator.clipboard.writeText(text)
  toast.success(`${label} copié`)
}

export function MachineDetailPanel({
  machine, token, isAdmin, profileName, deployLog, onDownloadLog, history, bitlocker, onFetchBitlockerKey,
  lapsPassword, onFetchLapsPassword, onSaveUserName, onSaveUserEmail, onSaveNotes, onClose, onMaterielRemplace, onStatutForce, onAdressageModifie, vm,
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
  useEffect(() => {
    let annule = false
    fetch(`${API_URL}/machines/${machine.mac}/adresse`, { headers: authHeader(token) })
      .then(r => r.ok ? r.json() : null)
      .then((a: AdresseMachine | null) => { if (!annule) setAdresse(a) })
      .catch(() => {})
    return () => { annule = true }
  }, [machine.mac, machine.status, machine.ip_cidr, token])

  return (
    <div className="osiris-sheet-overlay" {...fermerSiClicDehors(onClose)}>
      <div className="osiris-sheet">
        <div className="osiris-modal-header flex-shrink-0">
          <div className="min-w-0">
            <h2 className="text-sm font-bold text-white font-mono truncate">{machine.hostname}</h2>
            <p className="text-[10px] font-mono text-slate-600">{machine.mac.match(/.{1,2}/g)?.join(':').toUpperCase()}{profileName ? ` · ${profileName}` : ''}</p>
            {/* L'OU a quitté la liste (tour UX M6) : elle se lit ici. */}
            {machine.ou && <p className="text-[11px] font-mono text-slate-500 break-all" title="Unité d'organisation Active Directory">{machine.ou}</p>}
            {machine.deploy_mac && (
              /* Adaptateur USB-Ethernet affecté à ce déploiement. Disparaît tout seul
                 une fois la machine déployée : OSIRIS libère le dongle. */
              <p className="text-[10px] font-mono text-amber-600/80" title="Adaptateur USB-Ethernet affecté à ce déploiement — libéré automatiquement une fois la machine déployée">
                dongle : {machine.deploy_mac.match(/.{1,2}/g)?.join(':').toUpperCase()}
              </p>
            )}
          </div>
          <button onClick={onClose} className="text-slate-600 hover:text-slate-300 cursor-pointer transition-colors p-1 flex-shrink-0"><IcoX cls="w-4 h-4" /></button>
        </div>

        <div className="osiris-sheet-body p-5 space-y-4">
          {/* ── Adresse IP : d'où on la tient, et la commande pour s'y connecter ── */}
          <div>
            <p className="text-[9px] uppercase tracking-widest text-slate-600 mb-1.5">Adresse IP</p>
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
          </div>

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

          {/* ── Journal de déploiement (style terminal) ── */}
          <div>
            <div className="flex items-center justify-between mb-1.5">
              <p className="text-[9px] uppercase tracking-widest text-slate-600">
                {machine.status === 'deploying' ? 'Logs en direct' : 'Journal de déploiement'}
              </p>
              {/* Toujours proposé, même sans ligne à l'écran : le .txt sert l'historique
                  complet, y compris les tentatives précédant le déploiement courant. */}
              <button
                onClick={onDownloadLog}
                className="osiris-btn text-[10px] px-2 py-0.5 flex items-center gap-1"
                title="Télécharger le journal complet (toutes les tentatives) au format .txt"
              >
                <IcoDownload cls="w-3 h-3" /> .txt
              </button>
            </div>
            {deployLog.length > 0 ? (
              <pre ref={logRef} className="osiris-terminal text-[11px] font-mono leading-relaxed whitespace-pre-wrap">
                {deployLog.join('\n')}
                {machine.status === 'deploying' && <span className="osiris-terminal-cursor" />}
              </pre>
            ) : (
              <p className="text-[10px] font-mono text-slate-700">Aucune ligne pour le déploiement en cours</p>
            )}
          </div>

          {/* ── Statut déclaré à la main (fiche que plus rien ne met à jour) ── */}
          <ForcerStatut machine={machine} token={token} onForce={onStatutForce} />

          {/* ── Historique ── */}
          <div>
            <p className="text-[9px] uppercase tracking-widest text-slate-600 mb-1.5">Historique des déploiements</p>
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

          {/* ── Smoke tests ── */}
          {machine.smoke_status && (
            <div>
              <p className="text-[9px] uppercase tracking-widest text-slate-600 mb-1.5">
                Smoke tests
                <span className={`ml-2 font-bold ${machine.smoke_status === 'ok' ? 'text-emerald-500' : 'text-amber-400'}`}>
                  {machine.smoke_status === 'ok' ? 'Tous OK' : 'Alertes détectées'}
                </span>
              </p>
              <div className="space-y-px">
                {(() => {
                  try {
                    const tests: { name: string; ok: boolean; detail?: string }[] = JSON.parse(machine.smoke_results ?? '[]')
                    return tests.map((t, i) => (
                      <div key={i} className="flex items-center gap-2 text-[10px] font-mono py-0.5">
                        <span className={`w-3 h-3 rounded-full shrink-0 ${t.ok ? 'bg-emerald-600' : 'bg-amber-500'}`} />
                        <span className={t.ok ? 'text-slate-400' : 'text-amber-300'}>{t.name}</span>
                        {t.detail && !t.ok && <span className="text-slate-600">- {t.detail}</span>}
                      </div>
                    ))
                  } catch { return null }
                })()}
              </div>
            </div>
          )}

          {/* ── Inventaire materiel ── */}
          {(machine.hw_model || machine.hw_serial || machine.hw_cpu || machine.hw_disk_gb) && (
            <div>
              <p className="text-[9px] uppercase tracking-widest text-slate-600 mb-1.5">Inventaire matériel</p>
              <div className="flex flex-wrap gap-4 text-[10px] font-mono">
                {machine.hw_model && <span className="text-slate-400">{machine.hw_model}</span>}
                {machine.hw_cpu && <span className="text-slate-500">{machine.hw_cpu}</span>}
                {machine.hw_ram_gb ? <span className="text-slate-500">{machine.hw_ram_gb} Go RAM</span> : null}
                {machine.hw_disk_gb ? <span className="text-slate-500">{machine.hw_disk_gb} Go {machine.hw_disk_type || 'disque'}</span> : null}
                {machine.hw_serial && <span className="text-slate-600">S/N : {machine.hw_serial}</span>}
              </div>
            </div>
          )}

          {/* ── Remplacer le matériel (admins, PC physiques) ── */}
          {isAdmin && machine.hypervisor_id == null && (
            <RemplacerMateriel machine={machine} token={token} onRemplace={onMaterielRemplace} />
          )}

          {/* ── Chiffrement du disque (admins uniquement) : BitLocker, ou LUKS + TPM
               sur un poste Ubuntu (mêmes champs, même route). ── */}
          {isAdmin && (machine.os === 'windows' || machine.os === 'ubuntu') && (
            <div>
              <p className="text-[9px] uppercase tracking-widest text-slate-600 mb-1.5">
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
                        <span className="text-[9px] text-slate-600 w-24 shrink-0">{machine.os === 'windows' ? 'Cle 48 chiffres' : 'Cle de recuperation'}</span>
                        <span className="font-mono text-[10px] text-slate-300 tracking-wider break-all">{bitlocker.key}</span>
                        <button onClick={() => copy(bitlocker.key!, 'Cle')} className="osiris-btn text-[10px] px-2 py-0.5">Copier</button>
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
              <p className="text-[9px] uppercase tracking-widest text-slate-600 mb-1.5">Compte de la VM</p>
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

          {/* ── Mot de passe admin local : LAPS sous Windows, root sous Linux ── */}
          {isAdmin && (
            <div>
              <p className="text-[9px] uppercase tracking-widest text-slate-600 mb-1.5">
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
                      Derniere rotation : {new Date(machine.laps_rotated_at).toLocaleDateString('fr-FR', { day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit' })}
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

          {/* ── Machine virtuelle (Proxmox) ── */}
          {vm && (
            <div>
              <p className="text-[9px] uppercase tracking-widest text-slate-600 mb-1.5">Machine virtuelle</p>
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
                <p className="text-[9px] uppercase tracking-widest text-slate-600 flex items-center gap-1.5"><IcoCamera cls="w-3 h-3" /> Snapshots</p>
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

          {/* ── Utilisateur affecte ── */}
          <div>
            <p className="text-[9px] uppercase tracking-widest text-slate-600 mb-1.5">Utilisateur affecte (optionnel)</p>
            <div className="flex gap-2">
              <input
                placeholder="Nom"
                defaultValue={machine.user_name ?? ''}
                onBlur={e => { if (e.target.value !== (machine.user_name ?? '')) onSaveUserName(e.target.value) }}
                className="osiris-input text-xs flex-1"
              />
              <input
                placeholder="Email"
                defaultValue={machine.user_email ?? ''}
                onBlur={e => { if (e.target.value !== (machine.user_email ?? '')) onSaveUserEmail(e.target.value) }}
                className="osiris-input text-xs flex-1"
              />
            </div>
          </div>

          {/* ── Notes ── */}
          <div>
            <p className="text-[9px] uppercase tracking-widest text-slate-600 mb-1.5">Notes</p>
            <NotesField initial={machine.notes ?? ''} onSave={onSaveNotes} />
          </div>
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
