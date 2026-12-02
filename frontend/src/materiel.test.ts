// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { afficherMac, normaliserMac, remplacementImpossible } from './materiel'

describe('normaliserMac', () => {
  it('accepte les écritures courantes', () => {
    for (const s of ['C0:3E:BA:80:C1:7F', 'c0-3e-ba-80-c1-7f', ' c03eba80c17f ', 'c03e.ba80.c17f'])
      expect(normaliserMac(s)).toBe('c03eba80c17f')
  })
  it('refuse le reste', () => {
    for (const s of ['', 'c03eba80c17', 'c03eba80c17fz', 'g03eba80c17f']) expect(normaliserMac(s)).toBeNull()
  })
})

describe('afficherMac', () => {
  it('écrit par paires', () => expect(afficherMac('c03eba80c17f')).toBe('C0:3E:BA:80:C1:7F'))
})

describe('remplacementImpossible', () => {
  it('ni pour une VM ni pendant un déploiement', () => {
    expect(remplacementImpossible({ hypervisor_id: 3, status: 'deployed' })).toMatch(/VM/)
    expect(remplacementImpossible({ hypervisor_id: null, status: 'deploying' })).toMatch(/en cours/)
    expect(remplacementImpossible({ hypervisor_id: null, status: 'failed' })).toBeNull()
  })
})
