// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
/**
 * Ce que la confirmation de redéploiement doit dire de la machine visée.
 *
 * Le 04/12, PCBETA2602 (Pléiade, en service depuis octobre) a été remise en
 * redéploiement à la place de PCACME2602 : quelques lettres d'écart, et une
 * confirmation qui ne rappelait que le nom. Elle dit désormais CHEZ QUI est la
 * machine et DEPUIS QUAND elle tourne — ce qui distingue un PC en service d'un
 * PC qu'on est en train d'installer.
 */
import type { Machine } from './types'

export interface ResumeRedeploiement {
  client: string
  /** « installée le 22/10/2026, il y a 43 jours », « dernier déploiement en échec »… */
  etat: string
  /** Installée depuis plus d'une semaine : sans doute en service chez quelqu'un. */
  enService: boolean
  materiel: string
  /** Ce qui arrive concrètement au disque, selon PC ou VM. */
  consequence: string
}

const JOUR_MS = 24 * 3600 * 1000
export const SEUIL_EN_SERVICE_JOURS = 7

/** Jours de CALENDRIER entre la date et maintenant (« hier », « il y a 43 jours »).
 *  Compter des tranches de 24 h décalait d'un jour quand un changement d'heure
 *  tombait entre les deux dates, et le résultat dépendait du fuseau (la CI, en
 *  UTC, trouvait 42 jours là où Paris en trouvait 43). */
export function joursDepuis(iso: string, maintenant: Date): number {
  const d = new Date(iso)
  const jour = (x: Date) => Date.UTC(x.getFullYear(), x.getMonth(), x.getDate())
  return Math.max(0, Math.round((jour(maintenant) - jour(d)) / JOUR_MS))
}

function ilYa(jours: number): string {
  if (jours === 0) return "aujourd'hui"
  if (jours === 1) return 'hier'
  return `il y a ${jours} jours`
}

export function resumeRedeploiement(
  m: Machine, nomOrganisation: string | undefined, maintenant: Date = new Date(),
): ResumeRedeploiement {
  const client = nomOrganisation || m.client || 'sans organisation'
  let etat = 'jamais installée'
  let enService = false
  if (m.status === 'failed') {
    etat = 'dernier déploiement en échec'
  } else if (m.deployed_at) {
    const jours = joursDepuis(m.deployed_at, maintenant)
    const date = new Date(m.deployed_at).toLocaleDateString('fr-FR', { day: '2-digit', month: '2-digit', year: 'numeric' })
    etat = `installée le ${date}, ${ilYa(jours)}`
    enService = jours >= SEUIL_EN_SERVICE_JOURS
  }
  const materiel = [m.hw_model, m.hw_serial ? `n° ${m.hw_serial}` : ''].filter(Boolean).join(' — ')
  const consequence = m.proxmox_vm_id
    ? 'La VM redémarre tout de suite sur son installation : son disque sera effacé.'
    : 'Son disque sera effacé dès son prochain démarrage sur le réseau.'
  return { client, etat, enService, materiel, consequence }
}
