// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
// Catalogue d'applications : catégories, recherche et regroupement (logique pure).

type AppCatalogue = {
  name: string
  category: string
  winget_id?: string
  installer_file?: string
  install_type?: string
  apt_package?: string
}

/** Toutes les catégories présentes en base. Le formulaire de création n'en
 *  proposait que six sur neuf : « Communication », « Accès distant » et
 *  « Serveur » ne pouvaient pas être choisies. */
export const CATEGORIES: { valeur: string; libelle: string }[] = [
  { valeur: 'browser', libelle: 'Navigateurs' },
  { valeur: 'comm', libelle: 'Communication' },
  { valeur: 'office', libelle: 'Bureautique' },
  { valeur: 'security', libelle: 'Sécurité' },
  { valeur: 'remote', libelle: 'Accès distant' },
  { valeur: 'dev', libelle: 'Développement' },
  { valeur: 'media', libelle: 'Multimédia' },
  { valeur: 'server', libelle: 'Serveur' },
  { valeur: 'tools', libelle: 'Outils' },
]

export const libelleCategorie = (c: string) => CATEGORIES.find(x => x.valeur === c)?.libelle ?? c

const sansAccents = (t: string) => t.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase()

/** Cherche dans le nom, l'ID winget, le fichier d'installation et le paquet
 *  Linux, sans tenir compte des accents ni de la casse. */
export const correspondRecherche = (a: AppCatalogue, recherche: string): boolean => {
  const r = sansAccents(recherche.trim())
  if (!r) return true
  return [a.name, a.winget_id, a.installer_file, a.apt_package]
    .some(v => v && sansAccents(v).includes(r))
}

/** Groupes dans l'ordre de CATEGORIES (une catégorie inconnue va à la fin),
 *  applications triées par nom ; les groupes vides sont omis. */
export const grouperParCategorie = <T extends AppCatalogue>(apps: T[]): { categorie: string; apps: T[] }[] => {
  const ordre = (c: string) => { const i = CATEGORIES.findIndex(x => x.valeur === c); return i < 0 ? CATEGORIES.length : i }
  const groupes = new Map<string, T[]>()
  for (const a of apps) groupes.set(a.category, [...(groupes.get(a.category) ?? []), a])
  return [...groupes.entries()]
    .sort(([a], [b]) => ordre(a) - ordre(b) || a.localeCompare(b))
    .map(([categorie, liste]) => ({ categorie, apps: liste.sort((x, y) => x.name.localeCompare(y.name, 'fr')) }))
}

/** Ce qui s'installe sous Windows, en clair : l'ID winget (« Google.Chrome »),
 *  « MSI · agent.msi » pour un installeur dédié, ou null si rien. */
export const resumeWindows = (a: AppCatalogue): string | null =>
  a.install_type && a.install_type !== 'winget'
    ? (a.installer_file ? `${a.install_type.toUpperCase()} · ${a.installer_file}` : null)
    : (a.winget_id || null)
