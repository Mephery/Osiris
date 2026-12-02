// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
// Fermer une modale quand on clique à côté — mais seulement sur un VRAI clic à côté.
//
// Le navigateur envoie « click » au plus proche ancêtre commun du point où le bouton
// a été enfoncé et de celui où il a été relâché. Enfoncer dans un champ (pour
// sélectionner une adresse MAC) puis relâcher sur le fond sombre produit donc un
// clic… sur le fond : la modale se fermait et emportait la saisie. On exige ici que
// la pression ait AUSSI commencé sur le fond.
//
// Le témoin est posé sur l'élément lui-même (dataset) et non dans une variable :
// un nouveau rendu entre l'appui et le relâchement le conserve.

import type { MouseEvent } from 'react'

export const fermerSiClicDehors = (fermer: () => void) => ({
  onMouseDown: (e: MouseEvent<HTMLElement>) => {
    e.currentTarget.dataset.appuiDehors = e.target === e.currentTarget ? '1' : ''
  },
  onClick: (e: MouseEvent<HTMLElement>) => {
    const appuiDehors = e.currentTarget.dataset.appuiDehors === '1'
    e.currentTarget.dataset.appuiDehors = ''
    if (appuiDehors && e.target === e.currentTarget) fermer()
  },
})
