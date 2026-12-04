// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
/**
 * Modale de confirmation du redéploiement. Remplace un toast qui ne rappelait
 * que le nom : on validait sans lire (PCBETA2602 au lieu de PCACME2602, 04/12).
 * Le nom est en gros, le client et l'ancienneté juste dessous, et le bouton de
 * validation répète le nom. « Annuler » a le focus : Entrée ne réinstalle rien.
 */
import type { Machine } from './types'
import { resumeRedeploiement } from './redeploiement'

export default function ConfirmationRedeploiement({ machine, nomOrganisation, onAnnuler, onConfirmer }: {
  machine: Machine
  nomOrganisation: string | undefined
  onAnnuler: () => void
  onConfirmer: () => void
}) {
  const r = resumeRedeploiement(machine, nomOrganisation)
  return (
    <div className="osiris-overlay" onKeyDown={e => { if (e.key === 'Escape') onAnnuler() }}>
      <div className="osiris-modal osiris-modal--danger" role="dialog" aria-modal="true" aria-labelledby="titre-redeploiement">
        <div className="osiris-modal-header" style={{ borderBottomColor: 'rgba(185,28,28,0.25)' }}>
          <h2 id="titre-redeploiement" className="text-xs font-bold uppercase tracking-widest text-red-400">Réinstaller cette machine ?</h2>
        </div>
        <div className="p-6 space-y-5">
          <div>
            <p className="font-mono text-2xl text-white break-all">{machine.hostname}</p>
            <p className="text-sm text-slate-300 mt-1">chez <span className="font-semibold text-white">{r.client}</span></p>
            <p className={`text-xs mt-1 ${r.enService ? 'text-amber-400 font-semibold' : 'text-slate-500'}`}>{r.etat}</p>
            {r.materiel && <p className="text-xs text-slate-600 font-mono mt-1">{r.materiel}</p>}
          </div>
          {r.enService && (
            <p className="text-xs text-amber-400 leading-relaxed">
              Cette machine est sans doute en service. Vérifiez que c'est bien elle avant de continuer.
            </p>
          )}
          <p className="text-sm text-slate-400">{r.consequence} <span className="text-red-400 font-semibold">Tout ce qu'il contient sera perdu.</span></p>
          <div className="flex gap-3 justify-end">
            <button autoFocus onClick={onAnnuler} className="osiris-btn-ghost">Annuler</button>
            <button onClick={onConfirmer} className="osiris-btn osiris-btn--danger">Réinstaller {machine.hostname}</button>
          </div>
        </div>
      </div>
    </div>
  )
}
