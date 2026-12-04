// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
// Filtres de la liste des machines : logique pure, testable sans monter l'écran.

export type MachineFiltrable = {
  status?: string
  hypervisor_id?: number | null
  profile_id?: number | null
  deployed_at?: string | null
  statut_depuis?: string | null
  tests_en_echec?: string[]
  smoke_status?: string
  acquittement?: { raison: string } | null
}

/** '' = tous · 'physique' · 'vm' · 'hv:<id>' = les VM d'un hyperviseur précis. */
export const correspondType = (m: MachineFiltrable, filtre: string): boolean => {
  if (!filtre) return true
  const vm = m.hypervisor_id != null
  if (filtre === 'physique') return !vm
  if (filtre === 'vm') return vm
  if (filtre.startsWith('hv:')) return m.hypervisor_id === Number(filtre.slice(3))
  return true
}

/** '' = tous · 'aucun' = sans profil · sinon l'identifiant du profil. */
export const correspondProfil = (m: MachineFiltrable, filtre: string): boolean =>
  !filtre ? true : filtre === 'aucun' ? m.profile_id == null : m.profile_id === Number(filtre)

const JOUR = 86_400_000

/** '' · 'jour' · 'semaine' · 'mois' · 'ancien' (plus d'un mois) · 'jamais'. */
export const correspondDate = (m: MachineFiltrable, filtre: string, maintenant: number): boolean => {
  if (!filtre) return true
  if (!m.deployed_at) return filtre === 'jamais'
  if (filtre === 'jamais') return false
  const age = maintenant - new Date(m.deployed_at).getTime()
  return filtre === 'jour' ? age < JOUR
    : filtre === 'semaine' ? age < 7 * JOUR
    : filtre === 'mois' ? age < 30 * JOUR
    : filtre === 'ancien' ? age >= 30 * JOUR
    : true
}

/** Tests qui échouent PAR CONSTRUCTION sur un VLAN fermé : ils ne disent pas qu'une
 *  machine a un problème, seulement qu'elle ne sort pas sur internet. Les compter
 *  ferait remonter presque toutes les VM serveurs et noierait le reste. */
export const TESTS_ATTENDUS_EN_ECHEC = ['Acces internet (HTTPS)']

/** Seuils du « bloqué ». Un PC physique en attente n'est JAMAIS bloqué : il attend
 *  légitimement qu'on le démarre. Une VM, elle, démarre seule : trente minutes sans
 *  nouvelle (le seuil de la sonde de supervision), c'est qu'elle ne rappellera pas. */
const VM_EN_ATTENTE_MAX = 30 * 60_000
const EN_COURS_MAX = 2 * 3_600_000

/** Durée au-delà de laquelle un premier démarrage sans compte rendu est tenu pour
 *  coupé. Le plus long vu (applis + Office + WithSecure) dure moins d'une heure. */
const PREMIER_DEMARRAGE_MAX = 3 * 3_600_000

/** « Déployée » sans smoke tests depuis trop longtemps : le premier démarrage n'est
 *  pas allé au bout. WinPE poste « deployed » AVANT lui, et les smoke tests sont la
 *  dernière chose qu'il envoie — sans eux, la fiche restait verte pour un PC à
 *  moitié préparé (PCLB070, 04/11). */
export const premierDemarrageInacheve = (m: MachineFiltrable, maintenant: number): boolean =>
  m.status === 'deployed' && !m.smoke_status && !!m.deployed_at
  && maintenant - new Date(m.deployed_at).getTime() > PREMIER_DEMARRAGE_MAX

/** Pourquoi une machine demande qu'on s'en occupe — `null` si elle va bien. */
export const raisonATraiter = (m: MachineFiltrable, maintenant: number): string | null => {
  if (m.status === 'failed') return 'déploiement en échec'
  const depuis = m.statut_depuis ? maintenant - new Date(m.statut_depuis).getTime() : 0
  if (m.status === 'pending' && m.hypervisor_id != null && depuis > VM_EN_ATTENTE_MAX)
    return 'VM en attente sans nouvelles'
  if (m.status === 'deploying' && depuis > EN_COURS_MAX) return 'déploiement bloqué'
  if (premierDemarrageInacheve(m, maintenant)) return 'premier démarrage inachevé'
  const echecs = (m.tests_en_echec ?? []).filter(t => !TESTS_ATTENDUS_EN_ECHEC.includes(t))
  if (echecs.length) return `tests en échec : ${echecs.join(', ')}`
  return null
}

/** La raison de « À traiter », sauf si un opérateur a acquitté EXACTEMENT celle-là.
 *  Une autre raison (nouveau test en échec, déploiement bloqué…) fait revenir la
 *  machine : on a vu un souci, pas tous ceux qui suivront. Le serveur efface
 *  l'acquittement au redéploiement. */
export const resteATraiter = (m: MachineFiltrable, maintenant: number): string | null => {
  const raison = raisonATraiter(m, maintenant)
  return raison !== null && raison === m.acquittement?.raison ? null : raison
}

/** Tri par date de déploiement, LE PLUS RÉCENT D'ABORD en 'desc'. Une machine jamais
 *  déployée n'a pas de date : elle reste en bas dans les deux sens, sinon « les plus
 *  anciennes » commenceraient par une pile de fiches sans date. */
export const comparerDatesDeploiement = (
  a: MachineFiltrable, b: MachineFiltrable, sens: 'asc' | 'desc',
): number => {
  const ta = a.deployed_at ? new Date(a.deployed_at).getTime() : NaN
  const tb = b.deployed_at ? new Date(b.deployed_at).getTime() : NaN
  if (isNaN(ta) || isNaN(tb)) return isNaN(ta) === isNaN(tb) ? 0 : isNaN(ta) ? 1 : -1
  return sens === 'asc' ? ta - tb : tb - ta
}
