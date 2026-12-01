// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { decouperMotDePasse } from './motDePasse'

/** Un mot de passe à recopier À LA MAIN (console d'un poste, écran de
 *  connexion) : chiffres et lettres de couleurs différentes, par groupes de 5.
 *  Le 30/11, un mot de passe de 30 caractères d'un seul bloc a été mal recopié
 *  plusieurs fois. Les groupes ne sont qu'un affichage : rien n'est inséré dans
 *  le texte copié. */
export function MotDePasseLisible({ valeur }: { valeur: string }) {
  return (
    <span className="font-mono text-sm tracking-wider inline-flex flex-wrap gap-x-2" aria-label={valeur}>
      {decouperMotDePasse(valeur).map((groupe, i) => (
        <span key={i}>
          {groupe.map(({ c, sorte }, j) => (
            <span key={j} className={sorte === 'chiffre' ? 'text-amber-300' : sorte === 'lettre' ? 'text-green-400' : 'text-sky-300'}>{c}</span>
          ))}
        </span>
      ))}
    </span>
  )
}
