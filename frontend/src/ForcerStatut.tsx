// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useState } from 'react'
import { toast } from 'sonner'
import type { Machine } from './types'
import { authHeader } from './types'
import { lireReponse } from './api'
import { motifValide, statutsProposes, type StatutForcable } from './forcerStatut'

const API_URL = import.meta.env.VITE_API_URL ?? ''

/** Déclarer à la main « échec » ou « déployé » quand plus aucune machine ne
 *  mettra la fiche à jour (PC muet resté « en cours », fin jamais reçue).
 *  Jusqu'au 03/12, ça se faisait en base. Motif obligatoire : il est écrit
 *  dans le journal de déploiement et dans le journal d'audit. */
export function ForcerStatut({ machine, token, onForce }: {
  machine: Machine
  token: string
  onForce: () => void
}) {
  const proposes = statutsProposes(machine.status ?? '')
  const [ouvert, setOuvert] = useState(false)
  const [statut, setStatut] = useState<StatutForcable | null>(null)
  const [motif, setMotif] = useState('')
  const [envoi, setEnvoi] = useState(false)
  const choisi = proposes.find(s => s.valeur === statut) ?? null
  const fermer = () => { setOuvert(false); setStatut(null); setMotif('') }

  const forcer = () => {
    if (!choisi || !motifValide(motif)) return
    setEnvoi(true)
    fetch(`${API_URL}/machines/${machine.mac}/forcer-statut`, {
      method: 'POST',
      headers: { ...authHeader(token), 'Content-Type': 'application/json' },
      body: JSON.stringify({ statut: choisi.valeur, motif }),
    })
      .then(r => lireReponse(r, 'Changement de statut refusé'))
      .then(() => {
        toast.success(`${machine.hostname} : statut « ${choisi.libelle} » déclaré`)
        fermer()
        onForce()
      })
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setEnvoi(false))
  }

  if (!ouvert) return (
    <button type="button" onClick={() => setOuvert(true)}
      title="Pour une fiche qu'aucune machine ne mettra plus à jour (PC muet, fin jamais reçue)"
      className="osiris-btn-ghost text-[10px] px-2 py-1 border border-slate-700 rounded">
      Forcer le statut…
    </button>
  )

  return (
    <div className="border border-amber-800/60 rounded p-3 space-y-2">
      <p className="text-[9px] uppercase tracking-widest text-amber-500">Forcer le statut</p>
      <p className="text-[11px] text-slate-400 leading-relaxed">
        Pour une fiche que plus aucune machine ne mettra à jour. Pour réinstaller, utilisez plutôt
        <span className="text-white"> Redéployer</span>.
      </p>
      <div className="flex gap-2">
        {proposes.map(s => (
          <button key={s.valeur} type="button" onClick={() => setStatut(s.valeur)}
            className={`text-xs px-3 py-1 rounded border cursor-pointer ${
              statut === s.valeur
                ? (s.valeur === 'failed' ? 'border-red-500 text-red-300' : 'border-green-500 text-green-300')
                : 'border-slate-700 text-slate-400 hover:border-slate-500'}`}>
            {s.libelle}
          </button>
        ))}
      </div>
      {choisi && <p className="text-[11px] text-slate-400 leading-relaxed">{choisi.explication}</p>}
      {choisi && (
        <input autoFocus placeholder="Motif (obligatoire) : ex. « PC muet depuis hier, câble débranché »"
          value={motif} maxLength={500} onChange={e => setMotif(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') forcer() }}
          className="osiris-input text-xs w-full" />
      )}
      {choisi && <p className="text-[10px] text-slate-600">Le motif est écrit dans le journal de déploiement de la fiche et dans le journal d'audit.</p>}
      <div className="flex justify-end gap-2">
        <button type="button" onClick={fermer} className="osiris-btn-ghost text-xs">Annuler</button>
        <button type="button" disabled={!choisi || !motifValide(motif) || envoi} onClick={forcer}
          className="osiris-btn text-xs px-3 disabled:opacity-40">{envoi ? '…' : 'Déclarer'}</button>
      </div>
    </div>
  )
}
