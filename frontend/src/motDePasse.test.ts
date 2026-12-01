// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { decouperMotDePasse } from './motDePasse'

describe('decouperMotDePasse', () => {
  it('groupe par 5 sans perdre ni ajouter de caractère', () => {
    const g = decouperMotDePasse('abcde12345XY')
    expect(g.map(x => x.map(y => y.c).join(''))).toEqual(['abcde', '12345', 'XY'])
  })
  it('distingue chiffres, lettres et le reste', () => {
    expect(decouperMotDePasse('a7-').flat().map(x => x.sorte)).toEqual(['lettre', 'chiffre', 'autre'])
  })
})
