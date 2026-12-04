// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { NOUVELLE, aDesModifications, ranger, reprendre } from './brouillon'
import { EMPTY_FORM } from './types'

const vide = { ...EMPTY_FORM, organization_id: 1 }

describe('brouillon du formulaire machine', () => {
  it('une saisie fermée par erreur se retrouve à la réouverture', () => {
    const saisie = { ...vide, mac: '020000a00002', hostname: 'PCACME2603', hw_serial: '5CG00' }
    const b = ranger({}, NOUVELLE, saisie, vide)
    expect(reprendre(vide, b[NOUVELLE])).toEqual(saisie)
  })

  it("un formulaire fermé sans rien saisir ne laisse pas de brouillon", () => {
    expect(ranger({}, NOUVELLE, { ...vide }, vide)).toEqual({})
  })

  it('en modification, seuls les champs changés sont gardés, rejoués sur la fiche fraîche', () => {
    const fiche = { ...vide, mac: 'aa', hostname: 'PC1', notes: '', driver_pack_id: 3 }
    const b = ranger({}, 'aa', { ...fiche, notes: 'écran cassé' }, fiche)
    expect(b.aa).toEqual({ notes: 'écran cassé' })
    // Le pack a été corrigé côté serveur entre-temps : le brouillon ne le ramène pas.
    expect(reprendre({ ...fiche, driver_pack_id: 7 }, b.aa)).toMatchObject({ notes: 'écran cassé', driver_pack_id: 7 })
  })

  it('ranger un formulaire revenu à sa base efface le brouillon de cette clé seulement', () => {
    const b = { [NOUVELLE]: { hostname: 'X' }, aa: { notes: 'n' } }
    expect(ranger(b, NOUVELLE, vide, vide)).toEqual({ aa: { notes: 'n' } })
  })

  it('sait dire si le formulaire a été touché', () => {
    expect(aDesModifications(vide, vide)).toBe(false)
    expect(aDesModifications({ ...vide, mac: 'x' }, vide)).toBe(true)
  })
})
