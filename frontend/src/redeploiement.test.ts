// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { joursDepuis, resumeRedeploiement } from './redeploiement'
import type { Machine } from './types'

const MAINTENANT = new Date('2026-12-04T10:00:00')
const base: Machine = { mac: '020000a00001', client: '', os: 'windows', hostname: 'PCBETA2602', ou: '' }

describe('joursDepuis', () => {
  it('compte des jours de calendrier, changement d’heure ou pas', () => {
    // 22/10 (heure d'été) → 04/12 (heure d'hiver) : 43 jours quel que soit le fuseau.
    expect(joursDepuis('2026-10-22T10:20:22', new Date('2026-12-04T10:00:00'))).toBe(43)
    expect(joursDepuis('2026-12-03T23:59:00', new Date('2026-12-04T00:01:00'))).toBe(1)
    expect(joursDepuis('2026-12-04T08:00:00', new Date('2026-12-04T09:00:00'))).toBe(0)
  })
})

describe('resumeRedeploiement', () => {
  it('dit chez qui et depuis quand : le cas PCBETA2602 du 04/12', () => {
    const r = resumeRedeploiement(
      { ...base, status: 'deployed', deployed_at: '2026-10-22T10:20:22', hw_model: 'HP EliteBook 850 G8', hw_serial: '5CG0000001' },
      'Pléiade', MAINTENANT)
    expect(r.client).toBe('Pléiade')
    expect(r.etat).toBe('installée le 22/10/2026, il y a 43 jours')
    expect(r.enService).toBe(true)
    expect(r.materiel).toBe('HP EliteBook 850 G8 — n° 5CG0000001')
  })

  it("une machine installée dans la semaine n'est pas signalée en service", () => {
    const r = resumeRedeploiement({ ...base, status: 'deployed', deployed_at: '2026-12-04T09:01:05' }, 'Acme', MAINTENANT)
    expect(r.etat).toBe("installée le 04/12/2026, aujourd'hui")
    expect(r.enService).toBe(false)
  })

  it("un échec n'annonce pas de date d'installation", () => {
    const r = resumeRedeploiement({ ...base, status: 'failed', deployed_at: '2026-10-22T10:20:22' }, undefined, MAINTENANT)
    expect(r.etat).toBe('dernier déploiement en échec')
    expect(r.enService).toBe(false)
    expect(r.client).toBe('sans organisation')
  })

  it('le client libre sert quand il n’y a pas d’organisation', () => {
    expect(resumeRedeploiement({ ...base, client: 'Acme' }, undefined, MAINTENANT).client).toBe('Acme')
  })

  it('une VM est prévenue que ça part tout de suite', () => {
    expect(resumeRedeploiement({ ...base, proxmox_vm_id: 9005 }, 'Site-A', MAINTENANT).consequence).toMatch(/tout de suite/)
    expect(resumeRedeploiement(base, 'Site-A', MAINTENANT).consequence).toMatch(/prochain démarrage sur le réseau/)
  })
})
