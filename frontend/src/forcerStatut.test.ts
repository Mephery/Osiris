// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { motifValide, statutsProposes } from './forcerStatut'

describe('statutsProposes', () => {
  it("ne propose jamais « en cours » ni le statut déjà en place", () => {
    expect(statutsProposes('deploying').map(s => s.valeur)).toEqual(['failed', 'deployed'])
    expect(statutsProposes('failed').map(s => s.valeur)).toEqual(['deployed'])
    expect(statutsProposes('deployed').map(s => s.valeur)).toEqual(['failed'])
  })
})

describe('motifValide', () => {
  it('exige une vraie phrase', () => {
    expect(motifValide('   ')).toBe(false)
    expect(motifValide('a  b')).toBe(false)
    expect(motifValide('PC muet')).toBe(true)
    expect(motifValide('x'.repeat(501))).toBe(false)
  })
})
