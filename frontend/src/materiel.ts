// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
// Remplacement du matériel d'une fiche : logique pure.

/** « C0:3E:BA:80:C1:7F », « c0-3e-… » ou « c03eba80c17f » → « c03eba80c17f » ;
 *  null si ce n'est pas une MAC (12 chiffres hexadécimaux). Mêmes règles que le
 *  serveur (`validate_mac`), pour dire tout de suite ce qui ne va pas. */
export const normaliserMac = (saisie: string): string | null => {
  const m = saisie.trim().toLowerCase().replace(/[:\-.\s]/g, '')
  return /^[0-9a-f]{12}$/.test(m) ? m : null
}

/** « c03eba80c17f » → « C0:3E:BA:80:C1:7F », pour l'affichage. */
export const afficherMac = (mac: string) => (mac.toUpperCase().match(/.{2}/g) ?? []).join(':')

/** Pourquoi le remplacement n'est pas proposé sur cette fiche, ou null. */
export const remplacementImpossible = (m: { hypervisor_id?: number | null; status?: string }): string | null =>
  m.hypervisor_id != null ? "une VM n'a pas de matériel à remplacer"
    : m.status === 'deploying' ? 'déploiement en cours : attendez sa fin'
    : null
