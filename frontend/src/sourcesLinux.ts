// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.

/** Libellés courts des sources Linux, pour la liste du catalogue. */
export const SOURCES_LINUX: { valeur: string; libelle: string; aide: string }[] = [
  { valeur: 'apt', libelle: 'Ubuntu', aide: 'Paquet(s) des dépôts Ubuntu.' },
  { valeur: 'depot', libelle: "Dépôt de l'éditeur", aide: "Dépôt APT de l'éditeur (ou PPA), mis à jour automatiquement sur les postes." },
  { valeur: 'deb', libelle: 'Paquet .deb', aide: 'Fichier .deb téléchargé depuis une URL https.' },
  { valeur: 'snap', libelle: 'Snap', aide: 'Snap du Snap Store, mis à jour automatiquement par snapd.' },
  { valeur: 'utilisateur', libelle: 'Première connexion', aide: 'Installé dans le dossier de chaque personne à sa première connexion, sans droit admin.' },
]

export function libelleSourceLinux(source?: string): string {
  return SOURCES_LINUX.find(s => s.valeur === (source || 'apt'))?.libelle ?? (source || 'apt')
}

