// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useSyncExternalStore } from 'react'
import { authHeader } from './types'

/** Envoi d'une ISO par morceaux, hors de tout écran : il continue quand on
 *  change d'onglet dans OSIRIS, et l'en-tête l'affiche. Une coupure ne coûte
 *  que le morceau en cours, renvoyé tout seul ; onglet fermé, le serveur garde
 *  ce qu'il a reçu et rechoisir le même fichier reprend où on en était. */

const API_URL = import.meta.env.VITE_API_URL ?? ''
export const MORCEAU = 64 * 1024 * 1024
/** Échecs d'affilée avant d'abandonner (≈ 10 min de réseau coupé). */
export const ESSAIS_MAX = 20

export type Phase = 'preparation' | 'envoi' | 'attente' | 'verification' | 'fini' | 'erreur'
export interface EtatEnvoi {
  fichier: string; total: number; envoye: number; phase: Phase
  message: string; debut: number; reprisA: number; tentative: number
}
export interface ChampsImage { name: string; version: string; os: string; wim_name: string }

/** Pause avant de renvoyer un morceau : 5 s, 10 s, 20 s, puis 30 s. */
export const delaiReprise = (tentative: number): number => Math.min(30, 5 * 2 ** Math.max(0, tentative - 1))

let etat: EtatEnvoi | null = null
let xhrEnCours: XMLHttpRequest | null = null
let annule = false
let idEnvoi = ''
let jeton = ''
const abonnes = new Set<() => void>()
const publier = (e: EtatEnvoi | null) => { etat = e; abonnes.forEach(f => f()) }
const maj = (p: Partial<EtatEnvoi>) => etat && publier({ ...etat, ...p })

export function useEnvoiIso(): EtatEnvoi | null {
  return useSyncExternalStore(f => { abonnes.add(f); return () => abonnes.delete(f) }, () => etat)
}
export const envoiActif = () => !!etat && !['fini', 'erreur'].includes(etat.phase)
export const effacerEnvoi = () => { if (!envoiActif()) publier(null) }

const entetes = (): Record<string, string> => authHeader(jeton) as Record<string, string>
const attendre = (s: number) => new Promise(r => setTimeout(r, s * 1000))

class Refus extends Error {}

async function detail(r: Response): Promise<{ texte: string; recu?: number }> {
  try {
    const d = (await r.json())?.detail
    if (d && typeof d === 'object' && 'recu' in d) return { texte: '', recu: Number(d.recu) }
    return { texte: typeof d === 'string' ? d : `erreur ${r.status}` }
  } catch { return { texte: `erreur ${r.status}` } }
}

/** Un morceau, avec la progression octet par octet (fetch ne la donne pas). */
function envoyerMorceau(f: File, debut: number): Promise<number> {
  return new Promise((ok, ko) => {
    const xhr = new XMLHttpRequest()
    xhrEnCours = xhr
    xhr.open('PUT', `${API_URL}/images/envois/${idEnvoi}?debut=${debut}`)
    Object.entries(entetes()).forEach(([k, v]) => xhr.setRequestHeader(k, v))
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.upload.onprogress = e => maj({ envoye: debut + e.loaded, phase: 'envoi', message: '' })
    xhr.onload = () => {
      let d: { recu?: number; detail?: unknown } = {}
      try { d = JSON.parse(xhr.responseText) } catch { /* non JSON */ }
      if (xhr.status === 200 && typeof d.recu === 'number') return ok(d.recu)
      const det = d.detail as { recu?: number } | string | undefined
      if (xhr.status === 409 && det && typeof det === 'object' && typeof det.recu === 'number') return ok(det.recu)
      if (xhr.status >= 500 || xhr.status === 0 || xhr.status === 400) return ko(new Error('réseau'))
      ko(new Refus(typeof det === 'string' ? det : `Envoi refusé (erreur ${xhr.status})`))
    }
    xhr.onerror = () => ko(new Error('réseau'))
    xhr.onabort = () => ko(new Refus('annulé'))
    xhr.send(f.slice(debut, Math.min(debut + MORCEAU, f.size)))
  })
}

export async function lancerEnvoi(f: File, champs: ChampsImage, token: string, onFini: () => void) {
  if (envoiActif()) return
  annule = false; jeton = token
  // Fermer l'onglet du navigateur arrête l'envoi (ce qui est reçu reste gardé) : on le demande avant.
  const retenir = (e: BeforeUnloadEvent) => { e.preventDefault() }
  window.addEventListener('beforeunload', retenir)
  publier({ fichier: f.name, total: f.size, envoye: 0, phase: 'preparation', message: '', debut: Date.now(), reprisA: 0, tentative: 0 })
  try {
    // Un fichier que le navigateur ne peut pas lire (droits, autre propriétaire)
    // échouait en « erreur réseau » : on le teste avant de parler au serveur.
    try { await f.slice(0, 1).arrayBuffer() } catch {
      throw new Refus("Le navigateur ne peut pas lire ce fichier sur votre poste (droits : il appartient peut-être à un autre utilisateur). Rien n'a été envoyé.")
    }
    const r = await fetch(`${API_URL}/images/envois`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', ...entetes() },
      body: JSON.stringify({ fichier: f.name, taille: f.size, modifie_le: f.lastModified, ...champs }),
    })
    if (!r.ok) throw new Refus((await detail(r)).texte)
    const ouvert = await r.json() as { id: string; recu: number }
    idEnvoi = ouvert.id
    let pos = ouvert.recu
    maj({ envoye: pos, reprisA: pos, phase: 'envoi', message: pos ? 'Reprise où l’envoi s’était arrêté' : '' })
    let echecs = 0
    while (pos < f.size) {
      try {
        pos = await envoyerMorceau(f, pos)
        echecs = 0
        maj({ envoye: pos, tentative: 0 })
      } catch (e) {
        if (e instanceof Refus) throw e
        echecs += 1
        if (echecs > ESSAIS_MAX) throw new Refus("Connexion perdue trop longtemps. Ce qui est reçu est gardé : rechoisissez le même fichier pour reprendre.")
        const d = delaiReprise(echecs)
        maj({ phase: 'attente', tentative: echecs, message: `Connexion interrompue : nouvelle tentative dans ${d} s (${echecs}/${ESSAIS_MAX})` })
        await attendre(d)
        if (annule) throw new Refus('annulé')
      }
    }
    maj({ phase: 'verification', envoye: f.size, message: 'Vérification du fichier…' })
    const fin = await fetch(`${API_URL}/images/envois/${idEnvoi}/terminer`, { method: 'POST', headers: entetes() })
    if (!fin.ok) throw new Refus((await detail(fin)).texte)
    maj({ phase: 'fini', message: 'ISO reçue : OSIRIS la prépare.' })
    onFini()
  } catch (e) {
    const m = e instanceof Error ? e.message : String(e)
    maj({ phase: 'erreur', message: m === 'annulé' ? "Envoi annulé : rien n'a été gardé." : m })
  } finally {
    xhrEnCours = null
    window.removeEventListener('beforeunload', retenir)
  }
}

export function annulerEnvoi() {
  annule = true
  xhrEnCours?.abort()
  if (idEnvoi) fetch(`${API_URL}/images/envois/${idEnvoi}`, { method: 'DELETE', headers: entetes() }).catch(() => undefined)
}
