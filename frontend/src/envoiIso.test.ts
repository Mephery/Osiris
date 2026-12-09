// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { delaiReprise, ESSAIS_MAX, MORCEAU } from './envoiIso'

describe('reprise de l’envoi', () => {
  it('attend de plus en plus, sans dépasser 30 s', () => {
    expect([1, 2, 3, 4, 10].map(delaiReprise)).toEqual([5, 10, 20, 30, 30])
  })
  it('tient une dizaine de minutes de coupure avant d’abandonner', () => {
    const total = Array.from({ length: ESSAIS_MAX }, (_, i) => delaiReprise(i + 1)).reduce((a, b) => a + b, 0)
    expect(total).toBeGreaterThanOrEqual(8 * 60)
  })
  it('des morceaux sous la limite du serveur (64 Mo)', () => {
    expect(MORCEAU).toBe(64 * 1024 * 1024)
  })
})
