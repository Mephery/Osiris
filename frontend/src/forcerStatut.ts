// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
// Statut forcé à la main : ce qui est proposé selon le statut actuel (logique pure).

export type StatutForcable = 'failed' | 'deployed'

/** « En cours » ne se force jamais (il rouvrirait la fenêtre où les scripts à
 *  identifiants sont servis) ; « En attente », c'est le bouton Redéployer. */
export const STATUTS_FORCABLES: { valeur: StatutForcable; libelle: string; explication: string }[] = [
  { valeur: 'failed', libelle: 'Échec',
    explication: "Le déploiement n'aboutira pas (PC muet, abandonné). La fiche passe dans « À traiter », prête à être redéployée." },
  { valeur: 'deployed', libelle: 'Déployé',
    explication: "Le PC est bien installé mais la fin n'est jamais arrivée. Mêmes suites qu'une vraie fin : supervision Zabbix si elle est cochée, webhook de l'organisation." },
]

/** Les statuts proposés : tous sauf celui que la fiche a déjà. */
export const statutsProposes = (actuel: string) => STATUTS_FORCABLES.filter(s => s.valeur !== actuel)

/** Même règle que le serveur : au moins 5 caractères, 500 au plus, espaces compris. */
export const motifValide = (motif: string) => {
  const m = motif.split(/\s+/).filter(Boolean).join(' ')
  return m.length >= 5 && m.length <= 500
}
