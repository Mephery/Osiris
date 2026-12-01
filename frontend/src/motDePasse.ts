// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
export type Caractere = { c: string; sorte: 'lettre' | 'chiffre' | 'autre' }

/** Groupes de `taille` caractères, chacun typé pour sa couleur. */
export const decouperMotDePasse = (valeur: string, taille = 5): Caractere[][] => {
  const typés: Caractere[] = [...valeur].map(c => ({
    c, sorte: /[0-9]/.test(c) ? 'chiffre' : /[A-Za-z]/.test(c) ? 'lettre' : 'autre',
  }))
  const groupes: Caractere[][] = []
  for (let i = 0; i < typés.length; i += taille) groupes.push(typés.slice(i, i + taille))
  return groupes
}
