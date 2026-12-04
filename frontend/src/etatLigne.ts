// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
/**
 * Ce que la case « État » d'une ligne de la liste doit dire (tour UX M2, 04/12).
 *
 * Elle empilait le statut, la raison « à traiter », « ✓ Vu », la date et un
 * badge « 1 alerte » qui recomptait la même raison. Désormais : UNE pastille
 * qui résume, et une ligne de détail (ce qui ne va pas, la date, « vu »).
 */
import { raisonATraiter, type MachineFiltrable } from './filtresMachines'
import { libelleStatut } from './statuts'

export type Ton = 'ok' | 'attention' | 'echec' | 'encours' | 'attente'

export interface EtatLigne {
  libelle: string
  ton: Ton
  /** Ce qui ne va pas, ou ce qui se passe, en clair. */
  detail: string | null
  date: string | null
  /** Raison « à traiter » encore ouverte : c'est elle que « ✓ Vu » acquitte. */
  raisonOuverte: string | null
  /** Une raison a été vue et acquittée par quelqu'un. */
  acquitte: boolean
  /** Avancement d'un déploiement en cours (0-100), sinon null. */
  progression: number | null
}

type MachineLigne = MachineFiltrable & { dism_progress?: number }

const PREMIER_DEMARRAGE_EN_COURS = 3 * 3_600_000
const majuscule = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

export function dateCourte(iso: string): string {
  return new Date(iso).toLocaleDateString('fr-FR', { day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit' })
}

export function etatLigne(m: MachineLigne, maintenant: number): EtatLigne {
  const raison = raisonATraiter(m, maintenant)
  const acquitte = raison !== null && m.acquittement?.raison === raison
  const ouverte = raison !== null && !acquitte ? raison : null
  const base: EtatLigne = {
    libelle: libelleStatut(m.status), ton: 'attente', detail: null, date: null,
    raisonOuverte: ouverte, acquitte, progression: null,
  }
  switch (m.status) {
    case 'deploying': {
      const p = m.dism_progress ?? 0
      return { ...base, libelle: p > 0 ? `En cours · ${p} %` : 'En cours', progression: p,
        ton: ouverte ? 'attention' : 'encours', detail: ouverte ? 'Bloqué depuis plus de 2 h' : null }
    }
    case 'failed':
      // « déploiement en échec » répéterait la pastille : pas de détail.
      return { ...base, ton: 'echec' }
    case 'deployed': {
      const date = m.deployed_at ? dateCourte(m.deployed_at) : null
      if (ouverte) {
        return { ...base, libelle: 'À vérifier', ton: 'attention', date,
          // « App : Teams, App : TeamViewer » → « Teams, TeamViewer » : la pastille dit déjà le reste.
          detail: majuscule(ouverte.replace(/^tests en échec : /, '').replace(/App : /g, '')) }
      }
      const enCours = !m.smoke_status && !!m.deployed_at
        && maintenant - new Date(m.deployed_at).getTime() <= PREMIER_DEMARRAGE_EN_COURS
      return { ...base, ton: 'ok', date, detail: enCours ? 'Premier démarrage en cours' : null }
    }
    default:
      return { ...base, ton: ouverte ? 'attention' : 'attente', detail: ouverte ? majuscule(ouverte) : null }
  }
}
