// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { comparerDatesDeploiement, correspondDate, correspondProfil, correspondType, raisonATraiter, premierDemarrageInacheve, resteATraiter } from './filtresMachines'

const MAINTENANT = new Date('2026-09-18T17:00:00Z').getTime()
const ilY = (minutes: number) => new Date(MAINTENANT - minutes * 60_000).toISOString()

describe('correspondType', () => {
  const pc = { hypervisor_id: null }
  const vm = { hypervisor_id: 5 }
  it('sépare les physiques des VM', () => {
    expect(correspondType(pc, 'physique')).toBe(true)
    expect(correspondType(vm, 'physique')).toBe(false)
    expect(correspondType(vm, 'vm')).toBe(true)
  })
  it("isole les VM d'un hyperviseur", () => {
    expect(correspondType(vm, 'hv:5')).toBe(true)
    expect(correspondType(vm, 'hv:3')).toBe(false)
    expect(correspondType(pc, 'hv:5')).toBe(false)
  })
})

describe('correspondProfil', () => {
  it('trouve les machines sans profil, celles qui tombent sur le repli', () => {
    expect(correspondProfil({ profile_id: null }, 'aucun')).toBe(true)
    expect(correspondProfil({ profile_id: 13 }, 'aucun')).toBe(false)
    expect(correspondProfil({ profile_id: 13 }, '13')).toBe(true)
  })
})

describe('correspondDate', () => {
  it('range par ancienneté du déploiement', () => {
    expect(correspondDate({ deployed_at: ilY(60) }, 'jour', MAINTENANT)).toBe(true)
    expect(correspondDate({ deployed_at: ilY(60 * 24 * 40) }, 'mois', MAINTENANT)).toBe(false)
    expect(correspondDate({ deployed_at: ilY(60 * 24 * 40) }, 'ancien', MAINTENANT)).toBe(true)
  })
  it('« jamais » = aucune date de déploiement', () => {
    expect(correspondDate({ deployed_at: null }, 'jamais', MAINTENANT)).toBe(true)
    expect(correspondDate({ deployed_at: null }, 'semaine', MAINTENANT)).toBe(false)
  })
})

describe('premierDemarrageInacheve', () => {
  it("une machine déployée sans smoke tests depuis plus de 3 h n'a pas fini (PCLB070)", () => {
    const m = { status: 'deployed', smoke_status: '', deployed_at: ilY(60 * 24 * 9) }
    expect(premierDemarrageInacheve(m, MAINTENANT)).toBe(true)
    expect(raisonATraiter(m, MAINTENANT)).toBe('premier démarrage inachevé')
  })
  it('un premier démarrage encore en cours (moins de 3 h) ne l\'est pas encore', () => {
    expect(premierDemarrageInacheve({ status: 'deployed', smoke_status: '', deployed_at: ilY(40) }, MAINTENANT)).toBe(false)
  })
  it('des smoke tests reçus, même en alerte, disent que le premier démarrage est allé au bout', () => {
    expect(premierDemarrageInacheve({ status: 'deployed', smoke_status: 'warnings', deployed_at: ilY(600) }, MAINTENANT)).toBe(false)
    expect(premierDemarrageInacheve({ status: 'deployed', smoke_status: 'ok', deployed_at: ilY(600) }, MAINTENANT)).toBe(false)
  })
  it("seules les machines déployées sont concernées", () => {
    expect(premierDemarrageInacheve({ status: 'failed', smoke_status: '', deployed_at: ilY(600) }, MAINTENANT)).toBe(false)
  })
})

describe('raisonATraiter', () => {
  it('un échec est à traiter', () => {
    expect(raisonATraiter({ status: 'failed' }, MAINTENANT)).toMatch(/échec/)
  })
  it("une VM en attente depuis plus de 30 min ne rappellera pas", () => {
    expect(raisonATraiter({ status: 'pending', hypervisor_id: 5, statut_depuis: ilY(45) }, MAINTENANT)).not.toBeNull()
    expect(raisonATraiter({ status: 'pending', hypervisor_id: 5, statut_depuis: ilY(10) }, MAINTENANT)).toBeNull()
  })
  it("un PC physique en attente n'est jamais bloqué : il attend qu'on le démarre", () => {
    expect(raisonATraiter({ status: 'pending', hypervisor_id: null, statut_depuis: ilY(60 * 24 * 7) }, MAINTENANT)).toBeNull()
  })
  it("l'accès internet en échec sur un VLAN fermé n'est pas un problème", () => {
    expect(raisonATraiter({ status: 'deployed', tests_en_echec: ['Acces internet (HTTPS)'] }, MAINTENANT)).toBeNull()
    expect(raisonATraiter({ status: 'deployed', tests_en_echec: ['Acces internet (HTTPS)', 'Agent Zabbix'] }, MAINTENANT))
      .toBe('tests en échec : Agent Zabbix')
  })
})

describe('comparerDatesDeploiement', () => {
  const vieille = { hostname: 'vieille', deployed_at: ilY(60 * 24 * 10) }
  const recente = { hostname: 'recente', deployed_at: ilY(5) }
  const jamais = { hostname: 'jamais', deployed_at: null }
  const trier = (sens: 'asc' | 'desc') =>
    [jamais, vieille, recente].sort((a, b) => comparerDatesDeploiement(a, b, sens)).map(m => m.hostname)
  it("met le dernier déployé en tête en 'desc'", () => {
    expect(trier('desc')).toEqual(['recente', 'vieille', 'jamais'])
  })
  it('laisse les fiches jamais déployées en bas dans les deux sens', () => {
    expect(trier('asc')).toEqual(['vieille', 'recente', 'jamais'])
  })
})

describe('resteATraiter', () => {
  const echec = { status: 'deployed', smoke_status: 'warnings', deployed_at: ilY(60), tests_en_echec: ['App : WithSecure'] }
  it("retire la machine quand CETTE raison est acquittée", () => {
    const raison = raisonATraiter(echec, MAINTENANT)!
    expect(resteATraiter({ ...echec, acquittement: { raison } }, MAINTENANT)).toBeNull()
  })
  it('la fait revenir quand la raison change', () => {
    const acquittee = { ...echec, acquittement: { raison: raisonATraiter(echec, MAINTENANT)! } }
    const pire = { ...acquittee, tests_en_echec: ['App : WithSecure', 'Jonction domaine AD'] }
    expect(resteATraiter(pire, MAINTENANT)).toBe('tests en échec : App : WithSecure, Jonction domaine AD')
  })
  it("ne touche pas une machine sans acquittement", () => {
    expect(resteATraiter(echec, MAINTENANT)).toBe(raisonATraiter(echec, MAINTENANT))
  })
})
