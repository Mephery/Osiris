// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useState } from 'react'
import { toast } from 'sonner'
import type { Machine } from './types'
import { authHeader } from './types'
import { lireReponse } from './api'
import { afficherMac, normaliserMac, remplacementImpossible } from './materiel'

const API_URL = import.meta.env.VITE_API_URL ?? ''

/** « Ce PC est remplacé par un autre » : la fiche garde son nom, son profil,
 *  son organisation et son historique, mais suit la MAC du nouveau PC.
 *  Jusqu'au 02/12, ça se faisait en base, à la main (PCWS076). */
export function RemplacerMateriel({ machine, token, onRemplace }: {
  machine: Machine
  token: string
  onRemplace: (nouvelleMac: string) => void
}) {
  const [ouvert, setOuvert] = useState(false)
  const [saisie, setSaisie] = useState('')
  const [envoi, setEnvoi] = useState(false)
  const impossible = remplacementImpossible(machine)
  const mac = normaliserMac(saisie)
  const memeMac = mac === machine.mac

  const remplacer = () => {
    if (!mac || memeMac) return
    setEnvoi(true)
    fetch(`${API_URL}/machines/${machine.mac}/remplacer-materiel`, {
      method: 'POST',
      headers: { ...authHeader(token), 'Content-Type': 'application/json' },
      body: JSON.stringify({ nouvelle_mac: mac }),
    })
      .then(r => lireReponse<{ mac: string }>(r, 'Remplacement refusé'))
      .then(res => {
        toast.success(`${machine.hostname} suit maintenant ${afficherMac(res.mac)} : cliquez sur Redéployer`)
        setOuvert(false); setSaisie('')
        onRemplace(res.mac)
      })
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setEnvoi(false))
  }

  if (!ouvert) return (
    <div>
      <button type="button" disabled={!!impossible} onClick={() => setOuvert(true)}
        title={impossible ?? 'Ce PC est remplacé par un autre (panne, changement de modèle)'}
        className="osiris-btn-ghost text-[10px] px-2 py-1 border border-slate-700 rounded disabled:opacity-40 disabled:cursor-not-allowed">
        Remplacer le matériel…
      </button>
      {impossible && <span className="ml-2 text-[10px] text-slate-600">{impossible}</span>}
    </div>
  )

  return (
    <div className="border border-amber-800/60 rounded p-3 space-y-2">
      <p className="text-[9px] uppercase tracking-widest text-amber-500">Remplacer le matériel</p>
      <p className="text-[11px] text-slate-400 leading-relaxed">
        La fiche <span className="text-white">{machine.hostname}</span> passe au nouveau PC : même nom, profil,
        organisation et historique. L'inventaire et le pack de pilotes de l'ancien PC sont oubliés
        (les pilotes seront choisis pour le nouveau modèle). Ensuite : <span className="text-white">Redéployer</span>.
      </p>
      {machine.has_bitlocker && (
        <p className="text-[11px] text-amber-400 leading-relaxed">
          La clé BitLocker de l'ancien PC sera remplacée par celle du nouveau au déploiement.
          Si le disque de l'ancien PC doit encore être lu, copiez sa clé (section BitLocker) avant de redéployer.
        </p>
      )}
      <div className="flex gap-2 items-center">
        <span className="text-[10px] font-mono text-slate-600 flex-shrink-0">{afficherMac(machine.mac)} →</span>
        <input autoFocus placeholder="MAC du nouveau PC (ex : C0:3E:BA:80:C1:7F)" value={saisie}
          onChange={e => setSaisie(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') remplacer() }}
          className="osiris-input text-xs font-mono flex-1" />
      </div>
      {saisie && !mac && <p className="text-[10px] text-red-400">Pas une adresse MAC : 12 caractères hexadécimaux (0-9, A-F).</p>}
      {memeMac && <p className="text-[10px] text-red-400">C'est déjà la MAC de cette fiche.</p>}
      <div className="flex justify-end gap-2">
        <button type="button" onClick={() => { setOuvert(false); setSaisie('') }} className="osiris-btn-ghost text-xs">Annuler</button>
        <button type="button" disabled={!mac || memeMac || envoi} onClick={remplacer}
          className="osiris-btn text-xs px-3 disabled:opacity-40">{envoi ? '…' : 'Remplacer'}</button>
      </div>
    </div>
  )
}
