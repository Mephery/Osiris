// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
/**
 * Copier une fiche PC pour déployer des modèles à la chaîne (demande du 04/12) :
 * on ne saisit que la MAC et le numéro de série, OSIRIS propose le nom suivant.
 *
 * Liste BLANCHE de ce qui est recopié : ce qui décrit « comment installer » ce
 * modèle chez ce client. Jamais l'identité du poste (MAC, n° de série, matériel
 * relevé), ni la personne (utilisateur, notes), ni le dongle, ni le script
 * propre à la machine (il peut porter des secrets).
 */
import type { Machine } from './types'
import { EMPTY_FORM } from './types'

const RECOPIES = ['os', 'client', 'ou', 'organization_id', 'profile_id', 'driver_pack_id', 'supervised'] as const

/**
 * Nom suivant libre : PCACME2602 → PCACME2603 (longueur du numéro gardée,
 * noms déjà pris sautés, casse ignorée). Sans numéro final : vide, à saisir.
 */
export function nomSuivant(nom: string, existants: string[]): string {
  const m = /^(.*?)(\d+)$/.exec(nom)
  if (!m) return ''
  const pris = new Set(existants.map(n => n.toUpperCase()))
  const [, prefixe, chiffres] = m
  for (let n = Number(chiffres) + 1; n < Number(chiffres) + 1000; n++) {
    const candidat = prefixe + String(n).padStart(chiffres.length, '0')
    if (!pris.has(candidat.toUpperCase())) return candidat
  }
  return ''
}

export function copierFiche(source: Machine, existants: string[]): Machine {
  const copie: Machine = { ...EMPTY_FORM }
  for (const k of RECOPIES) (copie as unknown as Record<string, unknown>)[k] = source[k]
  copie.hostname = nomSuivant(source.hostname, existants)
  return copie
}

/** Une VM se crée depuis l'onglet VM (hyperviseur, gabarit) : pas de copie. */
export const copiable = (m: Machine) => m.hypervisor_id == null && !m.proxmox_vm_id
