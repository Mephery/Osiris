// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useState } from 'react'
import { toast } from 'sonner'
import type { Application } from './types'
import { authHeader } from './types'
import { lireReponse } from './api'
import { LogoApplication } from './appIcons'
import { EditeurLinux } from './CatalogueLinux'
import { EditeurWindows } from './CatalogueWindows'
import { CATEGORIES, correspondRecherche, grouperParCategorie, libelleCategorie, resumeWindows } from './catalogueApps'
import { libelleSourceLinux } from './sourcesLinux'

const API_URL = import.meta.env.VITE_API_URL ?? ''

/** Administration › Applications.
 *
 *  Avant le 02/12 : un cadre de sept lignes à faire défiler (barre presque
 *  invisible) pour 61 applications, sans recherche, des emojis, et la création
 *  tout en bas. On cherchait WithSecure sans le trouver. Ici : recherche, groupes
 *  par catégorie, la liste entière dans la page, et ce que chaque système
 *  installe lisible sans rien ouvrir. */
export function CatalogueApplications({ apps, token, onChange, onPatch, onDelete }: {
  apps: Application[]
  token: string
  onChange: () => void
  onPatch: (id: number, patch: Partial<Application>) => void
  onDelete: (id: number) => void
}) {
  const [recherche, setRecherche] = useState('')
  const [categorie, setCategorie] = useState('')
  const [ouvert, setOuvert] = useState<{ id: number; os: 'windows' | 'linux' } | null>(null)
  const [aSupprimer, setASupprimer] = useState<number | null>(null)
  const [creation, setCreation] = useState(false)
  const [nouvelle, setNouvelle] = useState({ name: '', category: 'tools', winget_id: '', apt_package: '' })

  const visibles = apps.filter(a => correspondRecherche(a, recherche) && (!categorie || a.category === categorie))
  const groupes = grouperParCategorie(visibles)
  const basculer = (id: number, os: 'windows' | 'linux') =>
    setOuvert(o => o?.id === id && o.os === os ? null : { id, os })

  const creer = (e: React.FormEvent) => {
    e.preventDefault()
    fetch(`${API_URL}/apps`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeader(token) },
      body: JSON.stringify({ ...nouvelle, name: nouvelle.name.trim(), winget_id: nouvelle.winget_id.trim(), apt_package: nouvelle.apt_package.trim() }),
    })
      .then(r => lireReponse<Application>(r, 'Création refusée'))
      .then(app => {
        toast.success(`${app.name} ajoutée`)
        setNouvelle({ name: '', category: nouvelle.category, winget_id: '', apt_package: '' })
        setCreation(false); setRecherche(app.name); setCategorie('')
        onChange()
      })
      .catch((err: Error) => toast.error(err.message))
  }

  return (
    <div className="osiris-table-wrap p-5 space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-xs font-bold uppercase tracking-widest text-slate-500 mr-2">
          Applications <span className="text-slate-700 normal-case tracking-normal font-mono">{visibles.length}/{apps.length}</span>
        </h2>
        <input placeholder="Rechercher (nom, ID winget, fichier, paquet)…" value={recherche}
          onChange={e => setRecherche(e.target.value)} className="osiris-input text-xs flex-1 min-w-[220px]" />
        <select value={categorie} onChange={e => setCategorie(e.target.value)} className="osiris-input text-xs w-44">
          <option value="">Toutes les catégories</option>
          {CATEGORIES.map(c => <option key={c.valeur} value={c.valeur}>{c.libelle}</option>)}
        </select>
        <button type="button" onClick={() => setCreation(c => !c)} className="osiris-btn text-xs px-3">
          {creation ? 'Fermer' : '+ Nouvelle application'}
        </button>
      </div>

      {creation && (
        <form onSubmit={creer} className="border border-dashed border-slate-700 rounded p-3 space-y-2">
          <div className="flex gap-2">
            <input required autoFocus placeholder="Nom (ex : Google Chrome)" value={nouvelle.name}
              onChange={e => setNouvelle({ ...nouvelle, name: e.target.value })} className="osiris-input text-xs flex-1 min-w-0" />
            <select value={nouvelle.category} onChange={e => setNouvelle({ ...nouvelle, category: e.target.value })} className="osiris-input text-xs w-44">
              {CATEGORIES.map(c => <option key={c.valeur} value={c.valeur}>{c.libelle}</option>)}
            </select>
          </div>
          <div className="flex gap-2">
            <input placeholder="ID winget (facultatif, ex : Google.Chrome)" value={nouvelle.winget_id}
              onChange={e => setNouvelle({ ...nouvelle, winget_id: e.target.value })} className="osiris-input text-xs flex-1 font-mono" />
            <input placeholder="Paquet(s) Ubuntu (facultatif)" value={nouvelle.apt_package}
              onChange={e => setNouvelle({ ...nouvelle, apt_package: e.target.value })} className="osiris-input text-xs flex-1 font-mono" />
          </div>
          <div className="flex items-center justify-between gap-2">
            <p className="text-[10px] text-slate-600">
              Installeur MSI/EXE, dépôt de l'éditeur, snap… : à régler ensuite avec les boutons Windows et Linux de l'application.
            </p>
            <button type="submit" className="osiris-btn text-xs px-4 flex-shrink-0">Ajouter</button>
          </div>
        </form>
      )}

      {groupes.length === 0 && <p className="text-slate-600 text-xs font-mono py-6 text-center">Aucune application ne correspond.</p>}

      {groupes.map(g => (
        <section key={g.categorie}>
          <h3 className="text-[10px] font-semibold uppercase tracking-widest text-slate-600 border-b border-slate-800 pb-1 mb-1">
            {libelleCategorie(g.categorie)} <span className="text-slate-700">· {g.apps.length}</span>
          </h3>
          <ul>
            {g.apps.map(a => {
              const win = resumeWindows(a)
              const enCours = ouvert?.id === a.id ? ouvert.os : null
              return (
                <li key={a.id} className="border-b border-slate-800/40 last:border-0">
                  <div className="flex items-center gap-3 py-1.5">
                    <LogoApplication nom={a.name} cls="w-5 h-5" />
                    <span className="text-sm text-white truncate flex-1 min-w-0" title={a.name}>{a.name}</span>
                    <button type="button" onClick={() => basculer(a.id, 'windows')}
                      title="Installation Windows (winget ou installeur MSI/EXE)"
                      className={`text-[10px] font-mono px-2 py-0.5 rounded border max-w-[260px] truncate cursor-pointer transition-colors ${
                        enCours === 'windows' ? 'border-blue-600 text-blue-300'
                        : win ? 'border-slate-700 text-slate-300 hover:border-slate-500' : 'border-slate-800 text-slate-700 hover:text-slate-500'}`}>
                      Windows · {win ?? '—'}
                    </button>
                    <button type="button" onClick={() => basculer(a.id, 'linux')}
                      title="Installation Linux (apt, dépôt de l'éditeur, .deb, snap…)"
                      className={`text-[10px] font-mono px-2 py-0.5 rounded border max-w-[200px] truncate cursor-pointer transition-colors ${
                        enCours === 'linux' ? 'border-blue-600 text-blue-300'
                        : a.apt_package ? 'border-slate-700 text-slate-300 hover:border-slate-500' : 'border-slate-800 text-slate-700 hover:text-slate-500'}`}>
                      Linux · {a.apt_package ? libelleSourceLinux(a.linux_source) : '—'}
                    </button>
                    {aSupprimer === a.id ? (
                      <span className="flex items-center gap-1 text-[10px] flex-shrink-0">
                        <span className="text-red-400">Supprimer ?</span>
                        <button type="button" onClick={() => { setASupprimer(null); onDelete(a.id) }} className="text-red-400 underline cursor-pointer">oui</button>
                        <button type="button" onClick={() => setASupprimer(null)} className="text-slate-500 underline cursor-pointer">non</button>
                      </span>
                    ) : (
                      <button type="button" onClick={() => setASupprimer(a.id)} title={`Supprimer ${a.name} du catalogue`}
                        className="text-slate-700 hover:text-red-400 text-xs px-1 cursor-pointer flex-shrink-0">✕</button>
                    )}
                  </div>
                  {enCours === 'windows' && <div className="pl-8"><EditeurWindows app={a} token={token} onSave={p => onPatch(a.id, p)} /></div>}
                  {enCours === 'linux' && <div className="pl-8"><EditeurLinux app={a} onSave={p => onPatch(a.id, p)} /></div>}
                </li>
              )
            })}
          </ul>
        </section>
      ))}
    </div>
  )
}
