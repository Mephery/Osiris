// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { authHeader } from './types'
import { lireReponse } from './api'
import { devinerImage, formatOctets, tempsRestant, versionValide, type OsImage } from './televersementIso'

const API_URL = import.meta.env.VITE_API_URL ?? ''

interface Envoi { envoye: number; total: number; debut: number; xhr: XMLHttpRequest }

/** Onglet Images : ajouter une image, depuis un fichier du poste (le cas
 *  courant : l'ISO téléchargée chez Microsoft) ou depuis une adresse web. */
export function AjoutImage({ token, onAjoute }: { token: string; onAjoute: () => void }) {
  const [source, setSource] = useState<'poste' | 'web'>('poste')
  const [fichier, setFichier] = useState<File | null>(null)
  const [champs, setChamps] = useState({ name: '', version: '', os: 'windows' as OsImage, wim_name: '', iso_url: '' })
  const [envoi, setEnvoi] = useState<Envoi | null>(null)
  const [maintenant, setMaintenant] = useState(0)   // horloge de l'envoi, tenue hors du rendu
  const entree = useRef<HTMLInputElement>(null)

  // Fermer l'onglet coupe l'envoi : le navigateur le demande avant.
  useEffect(() => {
    if (!envoi) return
    const retenir = (e: BeforeUnloadEvent) => { e.preventDefault() }
    window.addEventListener('beforeunload', retenir)
    const t = setInterval(() => setMaintenant(Date.now()), 1000)
    return () => { window.removeEventListener('beforeunload', retenir); clearInterval(t) }
  }, [envoi])

  const choisir = (f: File | null) => {
    setFichier(f)
    if (f) setChamps(c => ({ ...c, name: '', version: '', wim_name: '', ...devinerImage(f.name) }))
  }

  const versionOk = versionValide(champs.version)

  const televerser = () => {
    if (!fichier) return
    const q = new URLSearchParams({ name: champs.name, version: champs.version, os: champs.os, fichier: fichier.name, wim_name: champs.wim_name })
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `${API_URL}/images/televerser?${q}`)
    const h = authHeader(token) as Record<string, string>
    Object.entries(h).forEach(([k, v]) => xhr.setRequestHeader(k, v))
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.upload.onprogress = e => { setEnvoi(en => en && { ...en, envoye: e.loaded }); setMaintenant(Date.now()) }
    xhr.onload = () => {
      setEnvoi(null)
      let detail = ''
      try { detail = JSON.parse(xhr.responseText)?.detail ?? '' } catch { /* réponse non JSON */ }
      if (xhr.status === 201) {
        toast.success('ISO reçue : OSIRIS la prépare (suivi dans la liste ci-dessus)')
        setFichier(null); if (entree.current) entree.current.value = ''
        setChamps({ name: '', version: '', os: 'windows', wim_name: '', iso_url: '' })
        onAjoute()
      } else {
        toast.error(typeof detail === 'string' && detail ? detail : `Envoi refusé (erreur ${xhr.status})`)
      }
    }
    xhr.onerror = () => { setEnvoi(null); toast.error("Envoi interrompu (réseau ou serveur) : rien n'a été gardé, relancez-le") }
    xhr.onabort = () => { setEnvoi(null); toast.info("Envoi annulé : rien n'a été gardé") }
    setEnvoi({ envoye: 0, total: fichier.size, debut: Date.now(), xhr })
    xhr.send(fichier)
  }

  const depuisWeb = () => {
    fetch(`${API_URL}/images`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeader(token) },
      body: JSON.stringify({ name: champs.name, version: champs.version, os: champs.os, wim_name: champs.wim_name, iso_url: champs.iso_url }),
    })
      .then(r => lireReponse(r, 'Création refusée'))
      .then(() => { setChamps({ name: '', version: '', os: 'windows', wim_name: '', iso_url: '' }); onAjoute(); toast.success('Image ajoutée : téléchargement en cours') })
      .catch((e: Error) => toast.error(e.message))
  }

  const onglet = (v: 'poste' | 'web', libelle: string) => (
    <button type="button" onClick={() => setSource(v)} disabled={!!envoi}
      className={`text-xs px-3 py-1.5 border-b-2 ${source === v ? 'border-blue-500 text-slate-200' : 'border-transparent text-slate-500 hover:text-slate-300'}`}>
      {libelle}
    </button>
  )

  if (envoi) {
    const pct = envoi.total ? Math.floor(envoi.envoye / envoi.total * 100) : 0
    const reste = tempsRestant(envoi.envoye, envoi.total, (maintenant - envoi.debut) / 1000)
    return (
      <div className="space-y-2 pt-3 border-t border-slate-800/50">
        <div className="flex items-center justify-between gap-3 text-xs">
          <span className="text-slate-300 truncate">Envoi de {fichier?.name}</span>
          <button type="button" onClick={() => envoi.xhr.abort()} className="osiris-btn-ghost text-xs px-3 py-1 border border-slate-700 rounded flex-shrink-0">Annuler</button>
        </div>
        <div className="h-1.5 bg-slate-800 rounded-sm overflow-hidden">
          <div className="h-full bg-blue-500 transition-all duration-500" style={{ width: `${pct}%` }} />
        </div>
        <p className="text-[11px] text-slate-500">
          {pct} % · {formatOctets(envoi.envoye)} sur {formatOctets(envoi.total)}{reste && ` · encore ${reste} environ`}
          {pct >= 100 && ' · vérification du fichier…'}
        </p>
        <p className="text-[10px] text-slate-600">Gardez cet onglet ouvert jusqu'à la fin : le fermer coupe l'envoi.</p>
      </div>
    )
  }

  const pret = champs.name.trim() && versionOk
  return (
    <div className="space-y-2 pt-3 border-t border-slate-800/50">
      <div className="flex gap-1 border-b border-slate-800/60">
        {onglet('poste', 'Depuis mon poste')}
        {onglet('web', 'Depuis une adresse web')}
      </div>

      {source === 'poste' ? (
        <div className="flex items-center gap-3 flex-wrap">
          <input ref={entree} type="file" accept=".iso" className="hidden" onChange={e => choisir(e.target.files?.[0] ?? null)} />
          <button type="button" onClick={() => entree.current?.click()} className="osiris-btn-ghost text-xs px-3 py-1.5 border border-slate-700 rounded">
            Choisir une ISO…
          </button>
          <span className="text-xs text-slate-400 truncate">
            {fichier ? `${fichier.name} (${formatOctets(fichier.size)})` : "Aucun fichier choisi. L'ISO Windows se télécharge sur le site de Microsoft."}
          </span>
        </div>
      ) : (
        <input placeholder="Adresse de l'ISO (https://…)" value={champs.iso_url} onChange={e => setChamps({ ...champs, iso_url: e.target.value })}
          className="osiris-input text-xs font-mono w-full" />
      )}

      {(source === 'web' || fichier) && (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            <label className="sm:col-span-2 space-y-1">
              <span className="text-[10px] text-slate-500">Nom affiché</span>
              <input value={champs.name} onChange={e => setChamps({ ...champs, name: e.target.value })} placeholder="ex : Windows 11 25H2" className="osiris-input text-xs w-full" />
            </label>
            <label className="space-y-1">
              <span className="text-[10px] text-slate-500">Version</span>
              <input value={champs.version} onChange={e => setChamps({ ...champs, version: e.target.value })} placeholder="ex : 25H2" className="osiris-input text-xs font-mono w-full" />
            </label>
            <label className="space-y-1">
              <span className="text-[10px] text-slate-500">Système</span>
              <select value={champs.os} onChange={e => setChamps({ ...champs, os: e.target.value as OsImage })} className="osiris-input text-xs w-full">
                <option value="windows">Windows</option>
                <option value="ubuntu">Ubuntu</option>
                <option value="debian">Debian</option>
              </select>
            </label>
          </div>
          {champs.version && !versionOk && (
            <p role="alert" className="text-[11px] text-red-300">Version : lettres, chiffres, point, tiret ou souligné seulement (ex : 25H2).</p>
          )}
          {champs.os === 'windows' && (
            <label className="block space-y-1">
              <span className="text-[10px] text-slate-500">Nom de l'image sur le partage (facultatif : vide = install.wim ; à remplir pour garder Windows et Windows Server côte à côte)</span>
              <input value={champs.wim_name} onChange={e => setChamps({ ...champs, wim_name: e.target.value })} placeholder="ex : server2025.wim" className="osiris-input text-xs font-mono w-full" />
            </label>
          )}
          <div className="flex justify-end">
            {source === 'poste'
              ? <button type="button" onClick={televerser} disabled={!pret} className="osiris-btn text-xs disabled:opacity-50">↑ Téléverser</button>
              : <button type="button" onClick={depuisWeb} disabled={!pret || !champs.iso_url.trim()} className="osiris-btn text-xs disabled:opacity-50">↓ Télécharger</button>}
          </div>
        </>
      )}
    </div>
  )
}
