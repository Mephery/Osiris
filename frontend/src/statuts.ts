// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
/**
 * Libellés des statuts de déploiement, pour TOUT l'affichage. L'API garde ses
 * valeurs (`pending`, `deploying`, `deployed`, `failed`) ; l'écran les montrait
 * telles quelles, en anglais et en capitales (tour UX du 04/12, M1).
 */
const UNE: Record<string, string> = {
  pending: 'En attente',
  deploying: 'En cours',
  deployed: 'Déployée',
  failed: 'Échec',
}
const PLUSIEURS: Record<string, string> = {
  pending: 'En attente',
  deploying: 'En cours',
  deployed: 'Déployées',
  failed: 'En échec',
}

/** « Déployée », « Échec »… ; une valeur inconnue est rendue telle quelle. */
export const libelleStatut = (s: string | null | undefined): string => UNE[s ?? ''] ?? (s || 'En attente')

/** Pour un compteur : « 22 Déployées », « 2 En échec ». */
export const libelleStatutPluriel = (s: string): string => PLUSIEURS[s] ?? s
