// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.

/** L'onglet ouvert vit dans l'adresse (« #admin/reglages ») : une actualisation
 *  y ramène au lieu de retomber sur Machines, et un lien peut viser un onglet.
 *  Une adresse inconnue ou périmée retombe sur la valeur par défaut, sans bruit. */

export const ONGLETS = ['machines', 'dashboard', 'admin', 'infrastructure', 'journal'] as const
export type Onglet = typeof ONGLETS[number]

export const SOUS_ONGLETS_ADMIN = [
  'profiles', 'apps', 'images', 'drivers', 'capture', 'orgs', 'users', 'domains', 'vpn', 'etat', 'reglages',
] as const
export type SousOngletAdmin = typeof SOUS_ONGLETS_ADMIN[number]

const estDans = <T extends string>(liste: readonly T[], v: string): v is T =>
  (liste as readonly string[]).includes(v)

export const lireAdresse = (hash: string): { onglet: Onglet; sousOnglet: SousOngletAdmin } => {
  const [o = '', so = ''] = hash.replace(/^#/, '').split('/')
  return {
    onglet: estDans(ONGLETS, o) ? o : 'machines',
    sousOnglet: estDans(SOUS_ONGLETS_ADMIN, so) ? so : 'profiles',
  }
}

export const ecrireAdresse = (onglet: Onglet, sousOnglet: SousOngletAdmin): string =>
  onglet === 'admin' ? `#admin/${sousOnglet}` : onglet === 'machines' ? '' : `#${onglet}`
