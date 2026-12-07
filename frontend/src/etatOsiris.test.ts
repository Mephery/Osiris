// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { aTraiter, estCommande, gravite, parRubrique, phraseResume, type PointEtat } from './etatOsiris'

const p = (rubrique: string, libelle: string, etat: PointEtat['etat']): PointEtat =>
  ({ rubrique, libelle, etat, detail: '', conseil: '' })

describe('état d’OSIRIS', () => {
  const points = [p('Services', 'Base', 'ok'), p('Sauvegarde', 'Clé', 'attention'),
                  p('Sauvegarde', 'Nuit', 'echec'), p('Intégrations', 'GLPI', 'info')]

  it('à traiter : le plus grave d’abord, jamais les « info » ni les « ok »', () => {
    expect(aTraiter(points).map(x => x.libelle)).toEqual(['Nuit', 'Clé'])
  })
  it('rubriques dans l’ordre du serveur', () => {
    expect(parRubrique(points).map(([r, ps]) => [r, ps.length])).toEqual([['Services', 1], ['Sauvegarde', 2], ['Intégrations', 1]])
  })
  it('phrase du bilan, au pluriel juste', () => {
    expect(phraseResume({ echec: 0, attention: 0 })).toBeNull()
    expect(phraseResume({ echec: 1, attention: 0 })).toBe('1 point à corriger')
    expect(phraseResume({ echec: 2, attention: 1 })).toBe('2 points à corriger, 1 point à vérifier')
  })
  it('le voyant prend la couleur du plus grave', () => {
    expect(gravite({ echec: 1, attention: 3 })).toBe('echec')
    expect(gravite({ echec: 0, attention: 1 })).toBe('attention')
    expect(gravite({ echec: 0, attention: 0 })).toBe('ok')
  })
  it('reconnaît une commande à copier', () => {
    expect(estCommande('sudo systemctl restart caddy')).toBe(true)
    expect(estCommande('Relancer l’installation.')).toBe(false)
  })
})
