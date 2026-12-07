// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.

/** État d'OSIRIS (Administration > OSIRIS > État) et voyant de l'en-tête : la
 *  logique d'affichage, à part pour être testée. Le serveur fait les contrôles
 *  (backend/etat.py) ; ici on trie, on compte et on formule. */

export type EtatPoint = 'ok' | 'attention' | 'echec' | 'info'

export interface PointEtat {
  rubrique: string
  libelle: string
  etat: EtatPoint
  detail: string
  conseil: string
}

export interface Resume { echec: number; attention: number }

export interface EtatOsiris {
  version: string
  genere_le: string
  resume: Resume
  points: PointEtat[]
}

/** Petit carré de couleur devant chaque point (pas de pastille). */
export const marque = (e: EtatPoint): { classe: string; texte: string } => ({
  ok: { classe: 'bg-emerald-500', texte: 'OK' },
  attention: { classe: 'bg-amber-400', texte: 'À vérifier' },
  echec: { classe: 'bg-red-500', texte: 'À corriger' },
  info: { classe: 'bg-slate-500', texte: 'Information' },
}[e])

/** Ce qui demande une action, le plus grave d'abord. */
export const aTraiter = (points: PointEtat[]): PointEtat[] =>
  [...points.filter(p => p.etat === 'echec'), ...points.filter(p => p.etat === 'attention')]

/** Les points par rubrique, dans l'ordre où le serveur les donne. */
export const parRubrique = (points: PointEtat[]): [string, PointEtat[]][] => {
  const out = new Map<string, PointEtat[]>()
  for (const p of points) out.set(p.rubrique, [...(out.get(p.rubrique) ?? []), p])
  return [...out]
}

const pluriel = (n: number, mot: string) => `${n} ${mot}${n > 1 ? 's' : ''}`

/** La phrase du bilan, en tête de page et dans le voyant. `null` = tout va bien. */
export const phraseResume = (r: Resume): string | null => {
  const morceaux = [
    r.echec ? `${pluriel(r.echec, 'point')} à corriger` : '',
    r.attention ? `${pluriel(r.attention, 'point')} à vérifier` : '',
  ].filter(Boolean)
  return morceaux.length ? morceaux.join(', ') : null
}

/** Le voyant de l'en-tête : couleur du plus grave. */
export const gravite = (r: Resume): 'echec' | 'attention' | 'ok' =>
  r.echec ? 'echec' : r.attention ? 'attention' : 'ok'

/** Un conseil qui est une commande se montre en police à chasse fixe, à copier. */
export const estCommande = (conseil: string): boolean =>
  /^(sudo |journalctl |systemctl )/.test(conseil.trim())
