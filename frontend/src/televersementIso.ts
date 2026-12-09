// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.

/** Ajout d'une image (onglet Images) : ce qui se déduit du nom de l'ISO, et
 *  l'affichage de l'envoi. À part pour être testé. */

export type OsImage = 'windows' | 'ubuntu' | 'debian'

export interface Devine { os: OsImage; name: string; version: string; wim_name: string }

/** Ce que le nom du fichier dit de l'image. Un nom qu'on ne reconnaît pas
 *  laisse les champs vides : l'administrateur les remplit. */
export function devinerImage(fichier: string): Partial<Devine> {
  const n = fichier.replace(/\.iso$/i, '')
  const serveur = n.match(/server[ _-]?(20\d\d)/i)
  if (serveur) {
    return { os: 'windows', name: `Windows Server ${serveur[1]}`, version: serveur[1], wim_name: `server${serveur[1]}.wim` }
  }
  const win = n.match(/win(?:dows)?[ _-]?(1[01])\b/i) ?? n.match(/win(?:dows)?[ _-]?(1[01])[ _-]/i)
  if (win) {
    const v = n.match(/\b(\d\d[Hh]\d)\b/) ?? n.match(/[ _-](\d\d[Hh]\d)[ _-]/) ?? n.match(/(\d\d[Hh]\d)/)
    return { os: 'windows', name: `Windows ${win[1]}${v ? ` ${v[1].toUpperCase()}` : ''}`, version: v ? v[1].toUpperCase() : '', wim_name: '' }
  }
  const ubuntu = n.match(/ubuntu[ _-]?(\d+\.\d+(?:\.\d+)?)/i)
  if (ubuntu) return { os: 'ubuntu', name: `Ubuntu ${ubuntu[1]}`, version: ubuntu[1], wim_name: '' }
  const debian = n.match(/debian[ _-]?(\d+(?:\.\d+)*)/i)
  if (debian) return { os: 'debian', name: `Debian ${debian[1]}`, version: debian[1], wim_name: '' }
  return {}
}

/** Même règle que le serveur : la version entre dans des chemins de fichiers. */
export const versionValide = (v: string): boolean => /^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$/.test(v)

export const formatOctets = (o: number): string => {
  if (o >= 1024 ** 3) return `${(o / 1024 ** 3).toFixed(1).replace('.', ',')} Go`
  if (o >= 1024 ** 2) return `${Math.round(o / 1024 ** 2)} Mo`
  return `${Math.max(1, Math.round(o / 1024))} Ko`
}

/** « 2 min 30 s », « 45 s » ; rien tant que le débit n'est pas mesurable. */
export function tempsRestant(envoye: number, total: number, secondes: number): string {
  if (secondes < 2 || envoye <= 0 || envoye >= total) return ''
  const reste = Math.round((total - envoye) / (envoye / secondes))
  const m = Math.floor(reste / 60), s = reste % 60
  return m > 0 ? `${m} min ${String(s).padStart(2, '0')} s` : `${s} s`
}
