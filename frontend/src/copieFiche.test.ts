// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { copiable, copierFiche, nomSuivant } from './copieFiche'
import type { Machine } from './types'

describe('nomSuivant', () => {
  it('incrémente en gardant la longueur du numéro', () => {
    expect(nomSuivant('PCACME2602', [])).toBe('PCACME2603')
    expect(nomSuivant('PCWS099', [])).toBe('PCWS100')
    expect(nomSuivant('PC-007', [])).toBe('PC-008')
  })
  it('saute les noms déjà pris, sans tenir compte de la casse', () => {
    expect(nomSuivant('PCACME2602', ['PCACME2603', 'pcacme2604'])).toBe('PCACME2605')
  })
  it('sans numéro final, rien à proposer', () => {
    expect(nomSuivant('SRV-WIN-TPL', [])).toBe('')
  })
})

describe('copierFiche', () => {
  const source: Machine = {
    mac: '020000a00002', deploy_mac: '020000d00001', client: 'Acme', os: 'windows', hostname: 'PCACME2602',
    ou: 'OU=Portables,DC=acme,DC=local', organization_id: 1, profile_id: 6, driver_pack_id: 4, supervised: false,
    hw_serial: '5CG0000002', hw_model: 'HP ZBook', user_name: 'Jean', user_email: 'j@x', notes: 'écran rayé',
    status: 'deployed', smoke_status: 'warnings',
  }
  it("recopie la façon d'installer, propose le nom suivant", () => {
    const c = copierFiche(source, ['PCACME2602'])
    expect(c).toMatchObject({ os: 'windows', client: 'Acme', ou: source.ou, organization_id: 1, profile_id: 6, driver_pack_id: 4, supervised: false, hostname: 'PCACME2603' })
  })
  it("ne recopie jamais l'identité du poste, la personne ni l'état", () => {
    const c = copierFiche(source, [])
    expect(c.mac).toBe('')
    expect(c.hw_serial).toBe('')
    expect(c.deploy_mac).toBe('')
    for (const k of ['hw_model', 'user_name', 'user_email', 'notes', 'status', 'smoke_status'] as const) expect(c[k]).toBeUndefined()
  })
  it('les VM ne se copient pas', () => {
    expect(copiable(source)).toBe(true)
    expect(copiable({ ...source, hypervisor_id: 2 })).toBe(false)
  })
})
