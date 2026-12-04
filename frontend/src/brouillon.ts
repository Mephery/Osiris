// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
/**
 * Brouillons du formulaire machine : fermer la fenêtre (clic à côté, Annuler,
 * croix) ne perd plus la saisie — un collègue a tout perdu d'un clic à côté
 * (03/12). On ne garde que les champs CHANGÉS par rapport à la base du
 * formulaire : en modification, réappliquer une copie entière réécrirait des
 * valeurs périmées si la fiche a changé entre-temps (cf. formSnapshot).
 * Seul « Vider le formulaire » / « Annuler mes modifications » efface.
 */
import type { Machine } from './types'

/** Clé du brouillon de création ; les modifications sont rangées sous leur MAC. */
export const NOUVELLE = '__nouvelle__'

export type Brouillons = Record<string, Partial<Machine>>

export function differences(form: Machine, base: Machine): Partial<Machine> {
  const diff: Partial<Machine> = {}
  for (const k of Object.keys(form) as (keyof Machine)[]) {
    if (form[k] !== base[k]) (diff as Record<string, unknown>)[k] = form[k]
  }
  return diff
}

export function aDesModifications(form: Machine, base: Machine): boolean {
  return Object.keys(differences(form, base)).length > 0
}

export function reprendre(base: Machine, brouillon: Partial<Machine> | undefined): Machine {
  return brouillon ? { ...base, ...brouillon } : { ...base }
}

/** Range (ou retire, s'il n'y a rien) le brouillon d'une clé. */
export function ranger(brouillons: Brouillons, cle: string, form: Machine, base: Machine): Brouillons {
  const { [cle]: _ancien, ...autres } = brouillons
  void _ancien
  const diff = differences(form, base)
  return Object.keys(diff).length ? { ...autres, [cle]: diff } : autres
}
