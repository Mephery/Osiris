// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it, vi } from 'vitest'
import type { MouseEvent } from 'react'
import { fermerSiClicDehors } from './clicDehors'

// Doublures minimales : seuls target, currentTarget et dataset comptent.
const fond = { dataset: {} as Record<string, string> }
const champ = {}
const evt = (target: object) => ({ target, currentTarget: fond }) as unknown as MouseEvent<HTMLElement>

describe('fermerSiClicDehors', () => {
  it('ferme sur un vrai clic à côté (appui ET relâchement sur le fond)', () => {
    const fermer = vi.fn(); const h = fermerSiClicDehors(fermer)
    h.onMouseDown(evt(fond)); h.onClick(evt(fond))
    expect(fermer).toHaveBeenCalledOnce()
  })
  it('ne ferme PAS quand on enfonce dans un champ et relâche sur le fond', () => {
    const fermer = vi.fn(); const h = fermerSiClicDehors(fermer)
    h.onMouseDown(evt(champ)); h.onClick(evt(fond))
    expect(fermer).not.toHaveBeenCalled()
  })
  it('survit à un nouveau rendu entre appui et relâchement', () => {
    const fermer = vi.fn()
    fermerSiClicDehors(fermer).onMouseDown(evt(fond))
    fermerSiClicDehors(fermer).onClick(evt(fond))
    expect(fermer).toHaveBeenCalledOnce()
  })
})
