// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
// Logo d'une application du catalogue : son vrai logo s'il est connu
// (cf. logosApplications.ts), sinon un monogramme. Un emoji par application
// faisait amateur à côté des logos (remarque du 02/12).
import { LOGOS_APPLICATIONS } from './logosApplications'

/** Deux initiales au plus, prises hors parenthèses : « Microsoft 365 (abonnement) » → « M3 ». */
const initiales = (nom: string) => nom.replace(/\(.*?\)/g, '').trim().split(/[\s.-]+/)
  .filter(Boolean).slice(0, 2).map(m => m[0]).join('').toUpperCase() || '?'

export function LogoApplication({ nom, cls = 'w-5 h-5' }: { nom: string; cls?: string }) {
  const logo = LOGOS_APPLICATIONS[nom]
  if (logo) return (
    <svg viewBox="0 0 24 24" fill={logo.couleur} xmlns="http://www.w3.org/2000/svg"
      className={`inline-block shrink-0 ${cls}`} aria-hidden="true">
      <path d={logo.d} />
    </svg>
  )
  return (
    <span aria-hidden="true"
      className={`inline-flex shrink-0 items-center justify-center rounded-md bg-slate-800 text-slate-300 font-semibold text-[9px] leading-none ${cls}`}>
      {initiales(nom)}
    </span>
  )
}
