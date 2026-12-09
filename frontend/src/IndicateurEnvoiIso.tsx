// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useEnvoiIso } from './envoiIso'

/** En-tête : l'envoi d'ISO en cours, visible depuis n'importe quel onglet. */
export function IndicateurEnvoiIso({ onOuvrir }: { onOuvrir: () => void }) {
  const e = useEnvoiIso()
  if (!e) return null
  const pct = e.total ? Math.floor(e.envoye / e.total * 100) : 0
  const texte = e.phase === 'fini' ? 'ISO reçue'
    : e.phase === 'erreur' ? 'Envoi de l’ISO arrêté'
    : e.phase === 'attente' ? `Envoi de l’ISO : connexion interrompue (${pct} %)`
    : e.phase === 'verification' ? 'Envoi de l’ISO : vérification'
    : `Envoi de l’ISO : ${pct} %`
  const couleur = e.phase === 'erreur' ? 'text-red-300' : e.phase === 'attente' ? 'text-amber-300' : e.phase === 'fini' ? 'text-emerald-300' : 'text-blue-300'
  return (
    <button type="button" onClick={onOuvrir} className={`flex items-center gap-1.5 hover:underline ${couleur}`} title="Ouvrir Images OS">
      · {texte}
    </button>
  )
}
