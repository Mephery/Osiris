// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
/**
 * Menus d'actions nommées (tour UX du 04/12) : « CSV » en haut de la liste,
 * « ⋯ » et clic droit sur une ligne de machine.
 *
 * Le menu est rendu à la racine du document (portail), en position fixe. Rendu
 * dans la ligne, il passait SOUS les lignes suivantes : l'animation d'entrée des
 * lignes laisse une transformation qui fait de chaque ligne une couche à part,
 * où le z-index du menu ne vaut rien face aux voisines. On aurait cru le menu
 * transparent. Se ferme au choix d'une action, à Échap, à un clic ailleurs, au
 * défilement et au redimensionnement. Une action `danger` est rouge et à part.
 */
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

export interface ActionMenu {
  libelle: string
  onClick: () => void
  danger?: boolean
  desactive?: boolean
  titre?: string
}

/** Menu posé en un point de l'écran : sous un bouton, ou là où l'on a fait un clic droit. */
export function MenuFlottant({ x, y, alignerADroite = false, actions, onFermer, exclure }: {
  x: number
  y: number
  /** x est le bord DROIT du menu (menu sous un bouton à droite de l'écran). */
  alignerADroite?: boolean
  actions: ActionMenu[]
  onFermer: () => void
  /** Élément dont les clics ne ferment pas le menu (le bouton qui l'ouvre). */
  exclure?: HTMLElement | null
}) {
  const menu = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState({ left: x, top: y })
  // Recalé dans l'écran une fois sa taille connue (clic droit près d'un bord).
  useLayoutEffect(() => {
    const r = menu.current?.getBoundingClientRect()
    if (!r) return
    let left = alignerADroite ? x - r.width : x
    let top = y
    left = Math.max(8, Math.min(left, window.innerWidth - r.width - 8))
    if (top + r.height > window.innerHeight - 8) top = Math.max(8, y - r.height)
    setPos({ left, top })
  }, [x, y, alignerADroite])
  useEffect(() => {
    const dehors = (e: MouseEvent) => {
      const cible = e.target as Node
      if (menu.current?.contains(cible) || exclure?.contains(cible)) return
      onFermer()
    }
    const echap = (e: KeyboardEvent) => { if (e.key === 'Escape') onFermer() }
    document.addEventListener('mousedown', dehors)
    document.addEventListener('keydown', echap)
    window.addEventListener('scroll', onFermer, true)
    window.addEventListener('resize', onFermer)
    return () => {
      document.removeEventListener('mousedown', dehors)
      document.removeEventListener('keydown', echap)
      window.removeEventListener('scroll', onFermer, true)
      window.removeEventListener('resize', onFermer)
    }
  }, [onFermer, exclure])
  const normales = actions.filter(a => !a.danger)
  const dangereuses = actions.filter(a => a.danger)
  const ligne = (a: ActionMenu) => (
    <button key={a.libelle} type="button" role="menuitem" disabled={a.desactive} title={a.titre}
      onClick={() => { onFermer(); a.onClick() }}
      className={`osiris-menu-item${a.danger ? ' osiris-menu-item--danger' : ''}`}>
      {a.libelle}
    </button>
  )
  return createPortal(
    <div ref={menu} role="menu" className="osiris-menu" style={{ left: pos.left, top: pos.top }}
      onContextMenu={e => e.preventDefault()}>
      {normales.map(ligne)}
      {normales.length > 0 && dangereuses.length > 0 && <div className="osiris-menu-sep" />}
      {dangereuses.map(ligne)}
    </div>,
    document.body,
  )
}

/** Bouton qui ouvre un MenuFlottant juste en dessous de lui. */
export default function MenuBouton({ etiquette, titre, nom, actions, classeBouton = 'osiris-btn-contour' }: {
  etiquette: ReactNode
  titre?: string
  /** Nom lu par les lecteurs d'écran quand l'étiquette n'est qu'un symbole (« ⋯ »). */
  nom?: string
  actions: ActionMenu[]
  classeBouton?: string
}) {
  const bouton = useRef<HTMLButtonElement>(null)
  const [ouvert, setOuvert] = useState<{ x: number; y: number; bouton: HTMLButtonElement } | null>(null)
  return (
    <>
      <button ref={bouton} type="button" className={classeBouton} title={titre} aria-label={nom}
        aria-haspopup="menu" aria-expanded={!!ouvert}
        onClick={() => {
          if (ouvert) { setOuvert(null); return }
          const el = bouton.current!
          const r = el.getBoundingClientRect()
          setOuvert({ x: r.right, y: r.bottom + 4, bouton: el })
        }}>{etiquette}</button>
      {ouvert && (
        <MenuFlottant x={ouvert.x} y={ouvert.y} alignerADroite actions={actions}
          onFermer={() => setOuvert(null)} exclure={ouvert.bouton} />
      )}
    </>
  )
}
