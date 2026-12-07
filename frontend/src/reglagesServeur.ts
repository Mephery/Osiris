// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.

/** Réglages du serveur (Administration > OSIRIS > Réglages) : la logique de
 *  l'écran, à part pour être testée. Le serveur décrit chaque réglage (libellé,
 *  aide, provenance) : l'écran ne fait que l'afficher et calculer ce qui a
 *  changé. */

export type Provenance = 'interface' | 'fichier' | 'defaut' | 'vide'
export type GenreReglage = 'texte' | 'booleen' | 'lignes'

export interface Reglage {
  cle: string
  libelle: string
  aide: string
  genre: GenreReglage
  secret: boolean
  avance: boolean
  exemple: string
  defaut: string
  valeur: string | null        // null pour un secret : jamais renvoyé
  renseigne: boolean
  provenance: Provenance
  fichier_remplace: boolean
  modifie_le: string | null
  modifie_par: string
}

export interface GroupeReglages {
  id: 'zabbix' | 'glpi' | 'https'
  titre: string
  reglages: Reglage[]
}

export type EtatVerification = 'ok' | 'attention' | 'echec'
export interface Verification { libelle: string; etat: EtatVerification; detail: string }
export interface ResultatTest { verifications: Verification[]; reussi: boolean }

export type Saisie = Record<string, string>

/** « ip=nom,ip2=nom2 » (forme du .env) → une correspondance par ligne. */
export const enLignes = (v: string): string =>
  v.split(',').map(p => p.trim()).filter(Boolean)
    .map(p => p.includes('=') ? p.split('=').map(x => x.trim()).join(' = ') : p).join('\n')

/** Forme comparable à la valeur du serveur : celle qu'il enregistrera. */
const normaliser = (r: Reglage, v: string): string => {
  if (r.genre === 'lignes') {
    return v.split(/[\n,]/).map(p => p.trim()).filter(Boolean)
      .map(p => p.includes('=') ? p.split('=').map(x => x.trim()).join('=') : p).join(',')
  }
  if (r.genre === 'booleen') return v === '1' ? '1' : ''
  return v.trim()
}

/** Ce que les champs affichent à l'ouverture. Un secret part vide : on ne le
 *  connaît pas, et le laisser vide veut dire « garder l'actuel ». */
export const saisieInitiale = (g: GroupeReglages): Saisie =>
  Object.fromEntries(g.reglages.map(r => [
    r.cle,
    r.secret ? '' : r.genre === 'lignes' ? enLignes(r.valeur ?? '') : (r.valeur ?? ''),
  ]))

/** Les seules valeurs qui ont changé : l'enregistrement n'écrit qu'elles, pour
 *  qu'une ligne du .env qu'on n'a pas touchée continue de s'appliquer. */
export const modifications = (g: GroupeReglages, saisie: Saisie): Saisie => {
  const out: Saisie = {}
  for (const r of g.reglages) {
    const v = saisie[r.cle] ?? ''
    if (r.secret) {
      if (v.trim()) out[r.cle] = v.trim()
    } else if (normaliser(r, v) !== normaliser(r, r.genre === 'lignes' ? enLignes(r.valeur ?? '') : (r.valeur ?? ''))) {
      out[r.cle] = v
    }
  }
  return out
}

/** D'où vient la valeur qui s'applique, en clair. */
export const libelleProvenance = (r: Reglage): string => {
  // Une case décochée faute de réglage n'est pas « non renseignée » : c'est non.
  if (r.genre === 'booleen' && r.provenance === 'vide') return 'Valeur par défaut'
  switch (r.provenance) {
    case 'interface':
      return r.fichier_remplace
        ? 'Saisi ici : remplace la ligne du fichier .env'
        : 'Saisi ici'
    case 'fichier': return 'Vient du fichier .env du serveur'
    case 'defaut': return 'Valeur par défaut'
    default: return 'Non renseigné'
  }
}

/** Le lien qui efface la saisie de l'interface, et ce qu'il fait. */
export const libelleRetrait = (r: Reglage): string | null =>
  r.provenance !== 'interface' ? null
    : r.fichier_remplace ? 'Revenir au fichier .env'
    : r.defaut ? 'Revenir à la valeur par défaut'
    : 'Effacer la saisie'

/** Petit carré de couleur devant chaque vérification (pas de pastille). */
export const marqueVerification = (e: EtatVerification): { classe: string; texte: string } => ({
  ok: { classe: 'bg-emerald-500', texte: 'OK' },
  attention: { classe: 'bg-amber-400', texte: 'À vérifier' },
  echec: { classe: 'bg-red-500', texte: 'Échec' },
}[e])

/** Changer l'adresse HTTPS ne suffit pas : elle est gravée dans les gabarits
 *  Linux au scellement. On le dit AVANT d'enregistrer. */
export const avertissementAvantEnregistrement = (g: GroupeReglages, modifs: Saisie): string | null =>
  g.id === 'https' && 'OSIRIS_URL_HTTPS' in modifs
    ? "L'adresse HTTPS est gravée dans les gabarits Linux au scellement : ceux déjà scellés " +
      "garderont l'ancienne tant qu'ils ne seront pas rescellés.\n\nEnregistrer quand même ?"
    : null
