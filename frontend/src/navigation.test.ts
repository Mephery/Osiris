// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { ecrireAdresse, lireAdresse } from './navigation'

describe('navigation dans l’adresse', () => {
  it('aller-retour', () => {
    expect(lireAdresse(ecrireAdresse('admin', 'reglages'))).toEqual({ onglet: 'admin', sousOnglet: 'reglages' })
    expect(lireAdresse(ecrireAdresse('journal', 'profiles')).onglet).toBe('journal')
  })
  it('Machines laisse l’adresse nue', () => expect(ecrireAdresse('machines', 'vpn')).toBe(''))
  it('adresse vide ou inconnue : valeurs par défaut', () => {
    expect(lireAdresse('')).toEqual({ onglet: 'machines', sousOnglet: 'profiles' })
    expect(lireAdresse('#nimporte/quoi')).toEqual({ onglet: 'machines', sousOnglet: 'profiles' })
    expect(lireAdresse('#admin/disparu')).toEqual({ onglet: 'admin', sousOnglet: 'profiles' })
  })
})
