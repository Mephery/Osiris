// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { etatLigne } from './etatLigne'

const T = new Date('2026-12-04T12:00:00').getTime()
const ilYa = (h: number) => new Date(T - h * 3_600_000).toISOString()

describe('etatLigne : une pastille, un détail', () => {
  it('un test en échec : « À vérifier » et le nom du test, sans le recompter', () => {
    const e = etatLigne({ status: 'deployed', deployed_at: ilYa(48), smoke_status: 'warnings', tests_en_echec: ['Administrateur local (LAPS)'] }, T)
    expect(e).toMatchObject({ libelle: 'À vérifier', ton: 'attention', detail: 'Administrateur local (LAPS)', acquitte: false })
    expect(e.raisonOuverte).toBe('tests en échec : Administrateur local (LAPS)')
  })
  it('plusieurs applications en échec : leurs noms, sans « App : »', () => {
    expect(etatLigne({ status: 'deployed', deployed_at: ilYa(48), smoke_status: 'warnings', tests_en_echec: ['App : Teams', 'App : TeamViewer'] }, T).detail).toBe('Teams, TeamViewer')
  })
  it('une raison vue redevient « Déployée », marquée vue, sans bouton', () => {
    const e = etatLigne({ status: 'deployed', deployed_at: ilYa(48), smoke_status: 'warnings', tests_en_echec: ['Teams'],
      acquittement: { raison: 'tests en échec : Teams' } }, T)
    expect(e).toMatchObject({ libelle: 'Déployée', ton: 'ok', acquitte: true, raisonOuverte: null, detail: null })
  })
  it('le test d’accès internet, attendu en échec, ne rend pas la ligne orange', () => {
    expect(etatLigne({ status: 'deployed', deployed_at: ilYa(48), smoke_status: 'warnings', tests_en_echec: ['Acces internet (HTTPS)'] }, T).ton).toBe('ok')
  })
  it('déployée récemment sans compte rendu : premier démarrage en cours ; trop longtemps : à vérifier', () => {
    expect(etatLigne({ status: 'deployed', deployed_at: ilYa(1) }, T).detail).toBe('Premier démarrage en cours')
    expect(etatLigne({ status: 'deployed', deployed_at: ilYa(5) }, T)).toMatchObject({ libelle: 'À vérifier', detail: 'Premier démarrage inachevé' })
  })
  it('en cours : avancement dans la pastille ; bloqué : orange avec l’explication', () => {
    expect(etatLigne({ status: 'deploying', dism_progress: 45, statut_depuis: ilYa(0.2) }, T)).toMatchObject({ libelle: 'En cours · 45 %', ton: 'encours', progression: 45 })
    expect(etatLigne({ status: 'deploying', statut_depuis: ilYa(3) }, T)).toMatchObject({ ton: 'attention', detail: 'Bloqué depuis plus de 2 h' })
  })
  it('échec : rouge, sans répéter « déploiement en échec »', () => {
    expect(etatLigne({ status: 'failed' }, T)).toMatchObject({ libelle: 'Échec', ton: 'echec', detail: null })
  })
  it('VM en attente sans nouvelles : orange', () => {
    expect(etatLigne({ status: 'pending', hypervisor_id: 1, statut_depuis: ilYa(1) }, T)).toMatchObject({ libelle: 'En attente', ton: 'attention', detail: 'VM en attente sans nouvelles' })
    expect(etatLigne({ status: 'pending' }, T)).toMatchObject({ ton: 'attente', detail: null })
  })
})
