// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
/**
 * Bouton qui ouvre une petite liste d'actions nommées (tour UX du 04/12) :
 * « CSV » en haut de la liste des machines, et le menu « ⋯ » d'une ligne.
 * Se ferme au choix d'une action, à Échap ou à un clic ailleurs. Une action
 * `danger` est rouge et séparée des autres.
 */
import { useEffect, useRef, useState, type ReactNode } from 'react'

export interface ActionMenu {
  libelle: string
  onClick: () => void
  danger?: boolean
  desactive?: boolean
  titre?: string
}

export default function MenuBouton({ etiquette, titre, nom, actions, classeBouton = 'osiris-btn-contour', aDroite = true }: {
  etiquette: ReactNode
  titre?: string
  /** Nom lu par les lecteurs d'écran quand l'étiquette n'est qu'un symbole (« ⋯ »). */
  nom?: string
  actions: ActionMenu[]
  classeBouton?: string
  aDroite?: boolean
}) {
  const [ouvert, setOuvert] = useState(false)
  const boite = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!ouvert) return
    const dehors = (e: MouseEvent) => { if (!boite.current?.contains(e.target as Node)) setOuvert(false) }
    const echap = (e: KeyboardEvent) => { if (e.key === 'Escape') setOuvert(false) }
    document.addEventListener('mousedown', dehors)
    document.addEventListener('keydown', echap)
    return () => { document.removeEventListener('mousedown', dehors); document.removeEventListener('keydown', echap) }
  }, [ouvert])
  const normales = actions.filter(a => !a.danger)
  const dangereuses = actions.filter(a => a.danger)
  const ligne = (a: ActionMenu) => (
    <button key={a.libelle} type="button" role="menuitem" disabled={a.desactive} title={a.titre}
      onClick={() => { setOuvert(false); a.onClick() }}
      className={`osiris-menu-item${a.danger ? ' osiris-menu-item--danger' : ''}`}>
      {a.libelle}
    </button>
  )
  return (
    <div ref={boite} className="relative inline-block">
      <button type="button" className={classeBouton} title={titre} aria-label={nom} aria-haspopup="menu" aria-expanded={ouvert}
        onClick={() => setOuvert(o => !o)}>{etiquette}</button>
      {ouvert && (
        <div role="menu" className={`osiris-menu ${aDroite ? 'right-0' : 'left-0'}`}>
          {normales.map(ligne)}
          {normales.length > 0 && dangereuses.length > 0 && <div className="osiris-menu-sep" />}
          {dangereuses.map(ligne)}
        </div>
      )}
    </div>
  )
}
