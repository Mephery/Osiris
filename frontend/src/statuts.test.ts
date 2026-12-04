// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { libelleStatut, libelleStatutPluriel } from './statuts'

describe('libellés des statuts', () => {
  it('traduit les quatre statuts de l’API', () => {
    expect(['pending', 'deploying', 'deployed', 'failed'].map(libelleStatut)).toEqual(['En attente', 'En cours', 'Déployée', 'Échec'])
    expect(libelleStatutPluriel('deployed')).toBe('Déployées')
    expect(libelleStatutPluriel('failed')).toBe('En échec')
  })
  it('sans statut : en attente ; inconnu : tel quel', () => {
    expect(libelleStatut(undefined)).toBe('En attente')
    expect(libelleStatut('capture')).toBe('capture')
  })
})
