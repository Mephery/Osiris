// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useCallback, useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { authHeader } from './types'
import { lireReponse } from './api'
import { formatOctets } from './televersementIso'

const API_URL = import.meta.env.VITE_API_URL ?? ''

interface PiloteWinpe { nom: string; fichiers: string[]; taille: number }

/** Administration > Drivers : pilotes réseau ajoutés à WinPE. Sans eux, un PC
 *  dont WinPE ne connaît pas la carte s'arrête sur « pas de réseau » ; on ne
 *  pouvait jusqu'ici les déposer qu'en SSH sur le serveur. */
export function PilotesWinpe({ token }: { token: string }) {
  const [pilotes, setPilotes] = useState<PiloteWinpe[] | null>(null)
  const [envoi, setEnvoi] = useState(false)
  const entree = useRef<HTMLInputElement>(null)

  const charger = useCallback(() => {
    fetch(`${API_URL}/winpe-pilotes`, { headers: authHeader(token) })
      .then(r => lireReponse<PiloteWinpe[]>(r, 'Lecture des pilotes WinPE refusée'))
      .then(setPilotes)
      .catch((e: Error) => toast.error(e.message))
  }, [token])
  useEffect(() => { charger() }, [charger])

  const envoyer = (liste: FileList | null) => {
    if (!liste?.length) return
    const corps = new FormData()
    Array.from(liste).forEach(f => corps.append('fichiers', f))
    setEnvoi(true)
    fetch(`${API_URL}/winpe-pilotes`, { method: 'POST', headers: authHeader(token), body: corps })
      .then(r => lireReponse<{ nom: string; fichiers: string[] }>(r, 'Pilote refusé'))
      .then(p => { toast.success(`Pilote « ${p.nom} » ajouté : il sera chargé au prochain démarrage PXE`); charger() })
      .catch((e: Error) => toast.error(e.message))
      .finally(() => { setEnvoi(false); if (entree.current) entree.current.value = '' })
  }

  const supprimer = (p: PiloteWinpe) => {
    if (!window.confirm(`Retirer le pilote « ${p.nom} » de WinPE ?`)) return
    fetch(`${API_URL}/winpe-pilotes/${encodeURIComponent(p.nom)}`, { method: 'DELETE', headers: authHeader(token) })
      .then(r => lireReponse(r, 'Suppression refusée'))
      .then(charger)
      .catch((e: Error) => toast.error(e.message))
  }

  return (
    <div className="osiris-table-wrap p-5 space-y-3">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div className="space-y-1 max-w-3xl">
          <h2 className="text-sm font-semibold text-slate-500">Pilotes réseau de WinPE</h2>
          <p className="text-[11px] text-slate-500 leading-relaxed">
            Si un PC s'arrête dans WinPE sur « pas de réseau », WinPE ne connaît pas sa carte réseau. Téléchargez le
            pilote réseau de ce modèle chez le constructeur (Windows 10/11, 64 bits), extrayez-le, puis envoyez ici le
            .zip du pilote ou ses fichiers .inf, .sys et .cat. Il est chargé dès le prochain démarrage PXE, pour tous les PC.
          </p>
        </div>
        <input ref={entree} type="file" multiple accept=".zip,.inf,.sys,.cat,.dll" className="hidden" onChange={e => envoyer(e.target.files)} />
        <button type="button" onClick={() => entree.current?.click()} disabled={envoi}
          className="osiris-btn-ghost text-xs px-3 py-1.5 border border-slate-700 rounded disabled:opacity-50 flex-shrink-0">
          {envoi ? 'Envoi…' : 'Ajouter un pilote…'}
        </button>
      </div>
      {pilotes === null ? <p className="text-xs text-slate-600">Chargement…</p>
        : pilotes.length === 0 ? <p className="text-xs text-slate-600">Aucun pilote ajouté : WinPE utilise ceux de Windows.</p>
        : (
          <ul className="space-y-1">
            {pilotes.map(p => (
              <li key={p.nom} className="flex items-center justify-between gap-3 text-xs border border-slate-800/60 rounded px-3 py-1.5">
                <span className="min-w-0">
                  <span className="text-slate-200 font-mono">{p.nom}</span>
                  <span className="text-slate-500"> · {p.fichiers.join(', ')} · {formatOctets(p.taille)}</span>
                </span>
                <button type="button" onClick={() => supprimer(p)} className="osiris-btn-ghost text-[11px] px-2 py-1 border border-slate-700 rounded flex-shrink-0">Retirer</button>
              </li>
            ))}
          </ul>
        )}
    </div>
  )
}
